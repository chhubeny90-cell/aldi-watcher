"""Local Lidl watcher with journal-guarded, explicitly authorized free refill."""
import argparse
import hashlib
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import time

from playwright.async_api import async_playwright
from lidl_observe import Blocked, PORTAL, normalize_phone, inspect_page, require_origin, unique
from playwright.async_api import TimeoutError as PlaywrightTimeout
from lidl_overview_volume import VolumeEvidenceError, parse_overview_volume
from lidl_refill_display_notice import refill_notice_from_card
from lidl_booking_preview import preview
from lidl_local_booking import execute_refill
from lidl_local_database import Database

STATE = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'LidlWatcher'
CONFIG = STATE / 'config.json'
STATUS = STATE / 'status.json'
CREDENTIALS = STATE / 'credentials.dpapi'
SESSION = STATE / 'storage-state.json'
SESSION_STORAGE = STATE / 'session-storage.json'
SESSION_STORAGE_MARKER = '__lidl_watcher_restore_v1__'
HEALTHY_POLL_SECONDS = 20
ERROR_POLL_SECONDS = 20


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def report_base():
    return dict(checked_at=datetime.now(timezone.utc).isoformat(), observed_at=None,
                booking_enabled=False, booking_performed=False, account_verified=False,
                remaining_gb=None, remaining_mb=None, active_tariff=None,
                tariff_matches=False, below_one_gb=None, refill_available=None)


def load_credentials(path=None):
    """Read a user-bound PSCredential Export-Clixml; never log the plaintext."""
    path = CREDENTIALS if path is None else Path(path)
    if not path.is_file():
        raise Blocked('credentials_unavailable')
    script = r"""$ErrorActionPreference = 'Stop'
try {
  [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
  $credential = Import-Clixml -LiteralPath $env:LIDL_LOCAL_CREDENTIAL_FILE
  if ($credential -isnot [System.Management.Automation.PSCredential]) { exit 2 }
  @{username=$credential.UserName; password=$credential.GetNetworkCredential().Password} | ConvertTo-Json -Compress
} catch { exit 2 }
"""
    environment = os.environ.copy()
    # A Python child can inherit PowerShell 7 module paths that break PS 5.1.
    # Let the Windows PowerShell process reconstruct its own standard module path.
    environment.pop('PSModulePath', None)
    environment.pop('PSMODULEPATH', None)
    environment['LIDL_LOCAL_CREDENTIAL_FILE'] = str(path.resolve())
    try:
        completed = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
            capture_output=True, timeout=20, encoding='utf-8-sig',
            creationflags=subprocess.CREATE_NO_WINDOW, env=environment,
        )
        if completed.returncode:
            raise ValueError()
        value = json.loads(completed.stdout)
        if not isinstance(value, dict) or not all(isinstance(value.get(key), str) and value[key] for key in ('username', 'password')):
            raise ValueError()
        return value
    except Exception:
        raise Blocked('credentials_unavailable') from None


def load_config():
    try:
        value = json.loads(CONFIG.read_text(encoding='utf-8-sig'))
        value['expected_number'] = normalize_phone(value['expected_number'])
        if not re.fullmatch(r'(?:LIDL Connect )?Unlimited on Demand [SML]', value['expected_tariff'].strip(), re.I):
            raise ValueError()
        if not all(isinstance(value['selectors'].get(key), str) and value['selectors'][key].strip() for key in ('account', 'remaining', 'tariff')):
            raise ValueError()
        value['selectors'].setdefault('offer', '')
        value['selectors'].setdefault('button', '')
        return value
    except Exception:
        raise Blocked('configuration_invalid_or_missing') from None


async def restore_session(context):
    try:
        if SESSION.exists():
            saved = json.loads(SESSION.read_text(encoding='utf-8'))
            await context.add_cookies(saved.get('cookies', []))
            # Local storage is restored only at its recorded origin, never another site.
            origins = saved.get('origins', [])
            await context.add_init_script('const savedOrigins = ' + json.dumps(origins) + r''';
              for (const saved of savedOrigins) {
                if (saved.origin === location.origin) {
                  for (const item of saved.localStorage || []) {
                    if (localStorage.getItem(item.name) === null) localStorage.setItem(item.name, item.value);
                  }
                }
              }
            ''')
        if SESSION_STORAGE.exists():
            saved = json.loads(SESSION_STORAGE.read_text(encoding='utf-8'))
            if saved.get('origin') != 'https://kundenkonto.lidl-connect.de' or not isinstance(saved.get('items'), dict):
                raise ValueError()
            if not all(isinstance(key, str) and isinstance(value, str) for key, value in saved['items'].items()):
                raise ValueError()
            await context.add_init_script('(() => { const savedSession = ' + json.dumps(saved) + '; const marker = ' + json.dumps(SESSION_STORAGE_MARKER) + r''';
              if (location.origin === savedSession.origin && sessionStorage.getItem(marker) === null) {
                for (const [key, value] of Object.entries(savedSession.items)) {
                  if (sessionStorage.getItem(key) === null) sessionStorage.setItem(key, value);
                }
                sessionStorage.setItem(marker, '1');
              }
            })();''')
    except Exception:
        raise Blocked('saved_session_invalid') from None


async def save_session(context, page=None):
    temporary = SESSION.with_suffix('.tmp')
    await context.storage_state(path=str(temporary))
    temporary.replace(SESSION)
    candidates = [page] if page is not None else context.pages
    for candidate in candidates:
        try:
            require_origin(candidate)
        except Blocked:
            continue
        items = await candidate.evaluate('''marker => {
          const items={};
          for (let index=0; index<sessionStorage.length; index++) {
            const key=sessionStorage.key(index);
            if(key!==marker)items[key]=sessionStorage.getItem(key);
          }
          return items;
        }''', SESSION_STORAGE_MARKER)
        write_json(SESSION_STORAGE, {'origin': 'https://kundenkonto.lidl-connect.de', 'items': items})
        break


async def login_form_visible(page):
    require_origin(page)
    fields = page.locator("input[type='password']")
    return any([await fields.nth(index).is_visible() for index in range(await fields.count())])


async def login_once(page, config, wait_for_account=True):
    """Submit only the observed official login form, once. Never click refill."""
    require_origin(page)
    credentials = load_credentials()
    if normalize_phone(credentials['username']) != normalize_phone(config['expected_number']):
        raise Blocked('credential_target_mismatch')
    username = page.locator("input[type='tel']")
    password = page.locator("input[type='password']")
    submit = page.locator("button[type='submit']")
    for element in (username, password, submit):
        if await element.count() != 1 or not await element.is_visible():
            raise Blocked('login_form_unverified')
    await username.fill(credentials['username'])
    await password.fill(credentials['password'])
    credentials = None
    require_origin(page)
    if not await submit.is_enabled():
        raise Blocked('login_submit_disabled')
    await submit.click()
    try:
        if wait_for_account:
            await wait_account_ready(page, config)
        else:
            await password.wait_for(state='hidden', timeout=30000)
        require_origin(page)
    except Exception:
        raise Blocked('login_not_confirmed') from None
    return True


async def ensure_authenticated(page, config, wait_for_account=True):
    if await login_form_visible(page):
        return await login_once(page, config, wait_for_account=wait_for_account)
    require_origin(page)
    return False


async def wait_for_portal_view(page, config):
    require_origin(page)
    login = page.locator("input[type='password']:visible")
    account = page.locator(config['selectors']['account'])
    try:
        await login.or_(account).first.wait_for(state='visible', timeout=6500)
    except PlaywrightTimeout:
        pass
    require_origin(page)


def record_cycle(result):
    path = STATE / 'cycles.jsonl'
    try:
        if path.exists() and path.stat().st_size >= 5000000:
            path.replace(STATE / 'cycles.previous.jsonl')
        keys = ('checked_at','observed_at','status','reason','account_verified','tariff_matches',
                'remaining_mb','refill_tile_display_mb','booking_enabled','booking_performed',
                'booking_preview','booking_result','poll_target_seconds','recovery_event',
                'session_save_failed')
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({k:result.get(k) for k in keys}) + '\n')
    except OSError:
        pass


class LoginBackoff:
    def __init__(self):
        self.next_attempt = 0
        self.failures = 0

    async def ensure(self, page, config):
        if not await login_form_visible(page):
            return False
        now = time.monotonic()
        if now < self.next_attempt:
            raise Blocked('login_backoff')
        # Claim this attempt before issuing any provider request.
        self.next_attempt = now + min(3600, 300 * 2 ** min(self.failures, 4))
        try:
            result = await login_once(page, config)
        except Exception:
            self.failures += 1
            raise
        self.failures = 0
        return result


def notify(message='Kostenloser 1-GB-Refill verfügbar. Bitte im Kundenkonto manuell nachbuchen.'):
    script = """Add-Type -AssemblyName System.Windows.Forms
$notice = New-Object System.Windows.Forms.NotifyIcon
$notice.Icon = [System.Drawing.SystemIcons]::Information
$notice.Visible = $true
$notice.ShowBalloonTip(10000, 'Lidl-Watcher', $env:LIDL_LOCAL_NOTICE, [System.Windows.Forms.ToolTipIcon]::Info)
Start-Sleep -Seconds 12
$notice.Dispose()
"""
    environment = os.environ.copy()
    environment.pop('PSModulePath', None)
    environment.pop('PSMODULEPATH', None)
    environment['LIDL_LOCAL_NOTICE'] = message
    subprocess.Popen(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                     creationflags=subprocess.CREATE_NO_WINDOW,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=environment)


def canonical_tariff(value):
    normalized = ' '.join((value or '').split()).casefold()
    return re.sub(r'^lidl connect\s+', '', normalized)


def live_refill_authorized(config):
    """The live approval is limited to this SIM suffix and the S tariff."""
    try:
        return (config.get('enable_live_refill') is True
                and normalize_phone(config['expected_number']).endswith('9349')
                and canonical_tariff(config['expected_tariff']) == 'unlimited on demand s')
    except (Blocked, KeyError, TypeError, AttributeError):
        return False


def poll_interval(result):
    if result.get('reason') == 'portal_rate_limited':
        return max(120, result.get('retry_after_seconds', 120))
    if result.get('reason') == 'portal_access_blocked':
        return 120
    failed_read = (result.get('status') != 'OBSERVING'
                   or result.get('booking_preview') in {'portal_error', 'preview_evidence_unavailable'})
    return ERROR_POLL_SECONDS if failed_read else HEALTHY_POLL_SECONDS


def journal_blocker(config):
    """Keep unresolved operations visible without retrying the booking path."""
    try:
        target = normalize_phone(config['expected_number'])
        key = hashlib.sha256(target.encode('ascii')).hexdigest()
        records = Database(str(STATE / 'refill-transactions.sqlite')).get_blocking_recharges('lidlconnect', key)
        if records:
            return dict(reason='unresolved_' + records[0].status.lower(),
                        recharge_id=records[0].recharge_id,
                        created_at=records[0].created_at.isoformat())
    except Exception:
        return dict(reason='booking_journal_unavailable')
    return None


def acknowledge_previous_attempts(config):
    """Never blanket-release journal entries merely because a process restarts."""
    return 0


class RefillRecovery:
    """Release exactly one UNKNOWN after two fresh, verified full-tile reads.

    This establishes current service recovery, not the origin of a past refill.
    The journal retains UNKNOWN and records the release separately.
    """
    def __init__(self):
        self.previous = None

    def candidate(self, result, blocker, now):
        old = self.previous
        self.previous = None
        if (not blocker or blocker.get('reason') != 'unresolved_unknown'
                or not blocker.get('recharge_id')
                or result.get('booking_preview') != 'refill_full'
                or result.get('status') != 'OBSERVING'
                or result.get('account_verified') is not True
                or result.get('tariff_matches') is not True
                or result.get('refill_tile_display_mb') != 1000
                or result.get('refill_fraction_numerator_mb') != 1000
                or result.get('refill_fraction_denominator_mb') != 1000):
            return None
        try:
            observed = datetime.fromisoformat(result['observed_at'])
            age = (now - observed).total_seconds()
            if not 0 <= age <= 60:
                return None
        except (KeyError, TypeError, ValueError):
            return None
        rid = blocker['recharge_id']
        self.previous = (rid, observed)
        if old and old[0] == rid and 10 <= (observed - old[1]).total_seconds() <= 120:
            return rid
        # A duplicate or out-of-order reading must not advance the evidence.
        if old and old[0] == rid and observed <= old[1]:
            self.previous = old
        return None


def reconcile_full_refill(config, recovery, result, blocker):
    if not live_refill_authorized(config) or config.get('acknowledge_unknown_on_restart') is not True:
        recovery.previous = None
        return blocker
    rid = recovery.candidate(result, blocker, datetime.now(timezone.utc))
    if rid is None:
        return blocker
    try:
        key = hashlib.sha256(normalize_phone(config['expected_number']).encode('ascii')).hexdigest()
        db = Database(str(STATE / 'refill-transactions.sqlite'))
        db.manually_release_unknown(rid, 'lidlconnect', key, 'owner_policy_verified_full_refill_recovery')
        result['recovery_event'] = 'service_restored_refill_full_origin_unverified'
        recovery.previous = None
        return journal_blocker(config)
    except Exception:
        return blocker


async def check(page, config):
    base = report_base()
    try:
        separated = config.get('volume_layout') == 'overview-v2-separated'
        result = await inspect_page(page, normalize_phone(config['expected_number']),
                                    config['selectors'], identity_only=separated)
        expected = canonical_tariff(config['expected_tariff'])
        actual = canonical_tariff(result.get('active_tariff'))
        matches = actual == expected
        result['tariff_matches'] = matches
        result['below_one_gb'] = None if separated else result['remaining_gb'] < 1
        if separated:
            refill = await unique(page, config['selectors']['refill_card'], 'refill_card')
            refill_text = await refill.inner_text()
            overview_text = None
            try:
                overview = await unique(page, config['selectors']['remaining'], 'remaining')
                overview_text = await overview.inner_text(timeout=750)
                overview_fields = parse_overview_volume(overview_text)
            except (Blocked, VolumeEvidenceError, PlaywrightTimeout):
                overview_fields = parse_overview_volume(None)
            refill_fields = parse_overview_volume(None, refill_text)
            result.update(refill_fields)
            result.update({k: v for k, v in overview_fields.items() if k.startswith('overview_')})
            result['remaining_gb'] = result['overview_available_gb']
            result['remaining_mb'] = result['overview_available_mb']
            result['volume_scope'] = 'portal_available_total'
            try:
                offer = await unique(page, config['selectors']['offer'])
                button = await unique(offer, config['selectors']['button'])
                enabled = (await button.is_enabled()
                           and await button.get_attribute('aria-disabled') != 'true'
                           and await button.get_attribute('disabled') is None)
                shown, available, reason = refill_notice_from_card(result.get('active_tariff') or '', refill_text, await button.inner_text(), enabled)
            except Blocked:
                shown, available, reason = None, False, 'offer_not_visible_or_ambiguous'
            if (refill_fields['volume_reason'] in {'refill_usage_is_not_remaining', 'refill_remaining_ambiguous'}
                    or (refill_fields['refill_remaining_verified'] and refill_fields['refill_remaining_mb'] != shown)):
                shown, available, reason = None, False, 'refill_volume_conflicting'
            result['below_one_gb'] = shown < 1000 if shown is not None else None
            result.update(refill_tile_display_mb=shown, refill_available=available, refill_reason=reason,
                          notice=('Gratis-Refill: 1 GB verfuegbar. Manuell in der Lidl-Kontouebersicht oeffnen.'
                                  if available else None),
                          manual_refill_url=PORTAL if available else None)
        if not matches:
            result.update(status='BLOCKED', reason='configured_tariff_mismatch', refill_available=None, notice=None)
        return {**base, **result}
    except Blocked as exc:
        return {**base, 'status': 'BLOCKED', 'reason': str(exc)}
    except Exception:
        return {**base, 'status': 'BLOCKED', 'reason': 'account_read_failed'}


async def wait_account_ready(page, config, timeout=30.0, poll_interval=0.25):
    """Wait for real SPA account data, not merely an empty visible component."""
    deadline = asyncio.get_running_loop().time() + timeout
    reason = 'account_not_ready'
    while True:
        result = await check(page, config)
        if result['status'] == 'OBSERVING' and result.get('account_verified') and result.get('tariff_matches'):
            return result
        reason = result.get('reason', 'account_not_ready')
        if reason == 'unexpected_origin':
            raise Blocked(reason)
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise Blocked(reason)
        await asyncio.sleep(min(poll_interval, remaining))


PICKER = r'''({label}) => new Promise(resolve => {
  const banner = document.createElement('div');
  banner.dataset.lidlPicker='true';
  banner.textContent = 'Lidl-Watcher: ' + label + ' auswählen. Maus darüber, ↑ = größerer Bereich, ↓ = zurück, Klick = übernehmen, ESC = Abbruch. Kein Button wird betätigt.';
  banner.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;background:#fff2ad;color:#111;padding:18px;font:18px sans-serif;pointer-events:none';
  document.documentElement.append(banner);
  let selected=null, previousOutline='', children=[];
  const highlight = node => {if(selected)selected.style.outline=previousOutline;selected=node;previousOutline=node.style.outline;node.style.outline='3px solid #e60000';};
  const move = e => {if(e.target!==selected){children=[];highlight(e.target);}};
  const cleanup = () => {if(selected)selected.style.outline=previousOutline;banner.remove(); document.removeEventListener('mousemove',move,true);document.removeEventListener('click', click, true); document.removeEventListener('keydown', key, true);};
  const key = e => {
    if(e.key === 'Escape'){cleanup();resolve(null);}
    if(e.key === 'ArrowUp' && selected?.parentElement){e.preventDefault();children.push(selected);highlight(selected.parentElement);}
    if(e.key === 'ArrowDown' && children.length){e.preventDefault();highlight(children.pop());}
  };
  const click = e => {
    e.preventDefault(); e.stopImmediatePropagation();
    let node = selected || e.target, parts=[];
    while(node && node.nodeType === 1){
      if(node.id){parts.unshift('#'+CSS.escape(node.id));break;}
      let tag=node.tagName.toLowerCase(), n=1, prev=node;
      while((prev=prev.previousElementSibling)) if(prev.tagName===node.tagName)n++;
      parts.unshift(tag+':nth-of-type('+n+')');node=node.parentElement;
    }
    const selector=parts.join(' > ');
    cleanup();resolve(selector);
  };
  document.addEventListener('mousemove',move,true);document.addEventListener('click',click,true); document.addEventListener('keydown',key,true);
})'''


async def setup(page):
    # Dialogs are local; no credentials are requested or saved by this program.
    import tkinter as tk
    from tkinter import messagebox, simpledialog
    # Do not let a prematurely dismissed instruction dialog advance past login.
    # Only an observed logout control at the official origin admits account setup.
    write_json(STATUS, {**report_base(), 'status': 'BLOCKED', 'reason': 'waiting_for_manual_login'})
    while True:
        require_origin(page)
        logout = page.get_by_text(re.compile(r'^\s*(?:Abmelden|Logout|Ausloggen)\s*$', re.I))
        if any([await logout.nth(index).is_visible() for index in range(await logout.count())]):
            break
        if page.is_closed():
            raise Blocked('browser_closed')
        await asyncio.sleep(1)
    root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)
    messagebox.showinfo('Lidl-Watcher', 'Die Anmeldung wurde erkannt. Öffne die Übersicht mit Rufnummer, Restvolumen und aktivem Tarif und bestätige mit OK.', parent=root)
    number = simpledialog.askstring('Zielkonto', 'Deine einmalig hinterlegte Lidl-Rufnummer:', parent=root)
    if not number:
        raise Blocked('setup_cancelled')
    number = normalize_phone(number)
    tariff = simpledialog.askstring('Tarif', 'Exakter aktiver Tarifname (z. B. LIDL Connect Unlimited on Demand S):', parent=root)
    if not tariff or not re.fullmatch(r'(?:LIDL Connect )?Unlimited on Demand [SML]', tariff.strip(), re.I):
        raise Blocked('expected_tariff_invalid')
    selectors = dict(account='', remaining='', tariff='', offer='', button='')
    for key, label in [('account', 'Anzeige mit vollständiger Rufnummer'), ('remaining', 'Restvolumen inklusive Beschriftung und Einheit'), ('tariff', 'aktiven Tarifnamen')]:
        await page.bring_to_front()
        selectors[key] = await page.evaluate(PICKER, {'label': label})
        if not selectors[key]:
            raise Blocked('setup_cancelled')
    config = dict(expected_number=number, expected_tariff=tariff.strip(), selectors=selectors)
    initial = await check(page, config)
    if initial['status'] != 'OBSERVING':
        write_json(STATUS, initial)
        messagebox.showerror('Auswahl prüfen', 'Die drei ausgewählten Anzeigen konnten nicht bestätigt werden. Grund: ' + initial.get('reason', 'unknown') + '. Einrichtung erneut starten und beschriftete Anzeigen auswählen.', parent=root)
        raise Blocked('setup_validation_failed')
    if messagebox.askyesno('Optional: Refill-Nachweis', 'Ist ein einzelnes Refill-Angebot mit genau 1 GB und ausdrücklichem Gratispreis sichtbar? Dann jetzt Angebot und danach dessen Button auswählen. Ohne diese Auswahl bleibt Refill-Verfügbarkeit unbekannt.', parent=root):
        selectors['offer'] = await page.evaluate(PICKER, {'label': 'gesamtes 1-GB-Refill-Angebot inklusive Preis'})
        absolute_button = await page.evaluate(PICKER, {'label': 'Button innerhalb dieses Angebots'})
        if not selectors['offer'] or not absolute_button:
            raise Blocked('setup_cancelled')
        # Convert the captured absolute button path into a verified relative selector.
        offer = page.locator(selectors['offer'])
        button = page.locator(absolute_button)
        handle = await button.element_handle()
        relative = await offer.evaluate(r'''(offer, button) => {
          if(!offer.contains(button) || offer===button)return null;
          const parts=[];let node=button;
          while(node!==offer){let n=1,p=node;while((p=p.previousElementSibling))if(p.tagName===node.tagName)n++;
          parts.unshift(node.tagName.toLowerCase()+':nth-of-type('+n+')');node=node.parentElement;}
          return ':scope > '+parts.join(' > ');
        }''', handle)
        if not relative:
            raise Blocked('refill_button_outside_offer')
        selectors['button'] = relative
    write_json(CONFIG, config)
    messagebox.showinfo('Einrichtung gespeichert', 'Die lokale Sitzung und Auswahl sind gespeichert. Der Watcher liest jetzt alle 60 Sekunden. Status: ' + str(STATUS) + '. Nachbuchungen bleiben manuell.', parent=root)
    root.destroy()
    return config


async def apply_booking_preview(page, result):
    """Apply one read-only decision to status and the manual-refill signal."""
    result = dict(result)
    try:
        error_visible = any([
            await node.is_visible()
            for node in await page.get_by_text("Ein Fehler ist aufgetreten", exact=True).all()
        ])
        receipt_visible = await page.locator("#notification-box").is_visible()
        decision = preview(result, now=datetime.now(timezone.utc),
                           error_visible=error_visible, receipt_visible=receipt_visible)
    except Exception:
        decision = 'preview_evidence_unavailable'
    result.update(booking_preview=decision, booking_enabled=False, booking_performed=False)
    if decision != 'would_book_free_1gb' and result.get('refill_available') is True:
        result.update(refill_available=False, notice=None, manual_refill_url=None)
    return result


async def observe_current_cycle(page, config):
    # The loop already navigated once. A second reload and two 30-second waits
    # would silently defeat the requested 20-second retry cadence.
    return await apply_booking_preview(page, await wait_account_ready(page, config, timeout=8))


def warning_for(result):
    if result.get('booking_blocker'):
        return 'refill_unconfirmed', 'Lidl: Nachbuchung unbestätigt. Bitte den aktuellen Stand prüfen.'
    if result.get('status') != 'OBSERVING' or result.get('booking_preview') == 'portal_error':
        return 'portal_unavailable', 'Lidl: Datenstand momentan nicht prüfbar. Der Watcher versucht es weiter.'
    if result.get('refill_tile_display_mb') == 0:
        return 'refill_empty', 'Lidl: Refill-Anzeige bei 0 MB. Bitte aktuelle Versorgung prüfen.'
    return None, None


async def has_exact_refill_receipt(page):
    container = page.locator("#notification-box")
    if await container.count() != 1 or not await container.is_visible():
        return False
    message = container.get_by_text("Refill erfolgreich ausgef\u00fchrt", exact=True)
    return await message.count() == 1 and await message.is_visible()


async def book_local_candidate(page, config, evidence=None):
    if not live_refill_authorized(config):
        return 'authorized_sim_or_tariff_mismatch'

    async def read():
        return await apply_booking_preview(page, await check(page, config))

    async def locate():
        require_origin(page)
        if await page.locator('#notification-box').is_visible():
            return None
        offer = await unique(page, config['selectors']['offer'])
        button = await unique(offer, config['selectors']['button'])
        if (not await button.is_enabled()
                or await button.get_attribute('aria-disabled') == 'true'
                or await button.get_attribute('disabled') is not None):
            return None
        return button

    async def confirm():
        deadline = asyncio.get_running_loop().time() + 30
        saw_receipt = False
        receipt_observed_at = None
        while asyncio.get_running_loop().time() < deadline:
            require_origin(page)
            if any([await el.is_visible() for el in
                    await page.get_by_text("Ein Fehler ist aufgetreten", exact=True).all()]):
                return {}
            if not saw_receipt and await has_exact_refill_receipt(page):
                saw_receipt = True
                receipt_observed_at = datetime.now(timezone.utc).isoformat()
            if saw_receipt:
                post = await read()
                if post['status'] != 'OBSERVING' or post['booking_preview'] == 'portal_error':
                    return {}
                if post['booking_preview'] == 'refill_full':
                    return dict(post, fresh_provider_receipt=True, receipt_observed_at=receipt_observed_at,
                                confirmation_text='Refill erfolgreich ausgef\u00fchrt')
            await asyncio.sleep(0.5)
        return {}

    target = normalize_phone(config['expected_number'])
    key = hashlib.sha256(target.encode('ascii')).hexdigest()
    return await execute_refill(Database(str(STATE / 'refill-transactions.sqlite')), key, read, locate, confirm, evidence)


async def run(args):
    STATE.mkdir(parents=True, exist_ok=True)
    # OS lock prevents two watchers from using the same browser profile/status.
    import msvcrt
    lock = (STATE / 'watcher.lock').open('a+b')
    lock.seek(0); lock.write(b'0'); lock.flush(); lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise SystemExit('Ein Lidl-Watcher oder dessen Einrichtung läuft bereits.')
    if not args.setup and not CONFIG.exists():
        write_json(STATUS, {**report_base(), 'status': 'BLOCKED', 'reason': 'setup_required'})
        return 2
    config = None if args.setup else load_config()
    acknowledged = acknowledge_previous_attempts(config) if args.service and not args.once and config else 0
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(str(STATE / 'browser-profile'), headless=not args.setup)
        try:
            await restore_session(context)
            page = context.pages[0] if context.pages else await context.new_page()
            page.set_default_timeout(10000)
            if args.setup:
                await page.goto(PORTAL, wait_until='domcontentloaded', timeout=45000)
                config = await setup(page)
            authentication = LoginBackoff()
            recovery = RefillRecovery()
            context_closed = asyncio.Event()
            context.on('close', lambda *_: context_closed.set())
            notified = False
            last_warning = None
            while True:
                started = asyncio.get_running_loop().time()
                if context_closed.is_set():
                    raise Blocked('browser_context_closed')
                retry_after = 120
                try:
                    if page.is_closed():
                        page = await context.new_page()
                        page.set_default_timeout(10000)
                    response = await page.goto(PORTAL, wait_until='domcontentloaded', timeout=15000)
                    if response is not None and response.status == 429:
                        from email.utils import parsedate_to_datetime
                        raw = response.headers.get('retry-after', '')
                        try:
                            retry_after = int(raw)
                        except ValueError:
                            try:
                                retry_after = int((parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()) + 1
                            except (TypeError, ValueError, OverflowError):
                                retry_after = 120
                        raise Blocked('portal_rate_limited')
                    if response is not None and response.status >= 400:
                        raise Blocked('portal_access_blocked')
                    # The Angular login form mounts after DOMContentLoaded.
                    await wait_for_portal_view(page, config)
                    await authentication.ensure(page, config)
                    result = await observe_current_cycle(page, config)
                except Blocked as exc:
                    result = {**report_base(), 'status': 'BLOCKED', 'reason': str(exc)}
                    if str(exc) == 'portal_rate_limited':
                        result['retry_after_seconds'] = max(120, retry_after)
                except Exception:
                    result = {**report_base(), 'status': 'BLOCKED', 'reason': 'session_or_portal_unavailable'}
                else:
                    if result['status'] == 'OBSERVING':
                        try:
                            await save_session(context, page=page)
                        except Exception:
                            result['session_save_failed'] = True
                if 'booking_preview' not in result:
                    result = await apply_booking_preview(page, result)
                enabled = (args.service and not args.once and not args.setup
                           and live_refill_authorized(config))
                blocker = journal_blocker(config) if enabled else None
                if enabled:
                    blocker = reconcile_full_refill(config, recovery, result, blocker)
                if config.get('enable_live_refill') is True and not live_refill_authorized(config):
                    blocker = dict(reason='authorized_sim_or_tariff_mismatch')
                result.update(booking_module='connected', booking_enabled=enabled,
                              booking_ready=enabled and blocker is None and result['booking_preview'] == 'would_book_free_1gb',
                              booking_blocker=blocker)
                result['prior_attempts_acknowledged_on_restart'] = acknowledged
                if blocker is not None:
                    result.update(booking_result='prior_transaction_or_lock' if enabled else 'authorization_blocked',
                                  notice=None, manual_refill_url=None)
                elif enabled and result['booking_preview'] == 'would_book_free_1gb':
                    evidence = {}
                    booking_result = await book_local_candidate(page, config, evidence)
                    result.update(booking_result=booking_result, booking_performed=booking_result == 'success',
                                  refill_available=False, notice=None, manual_refill_url=None,
                                  booking_evidence=evidence, booking_ready=False)
                    if booking_result == 'success':
                        result.update(refill_tile_display_mb=evidence['refill_after_mb'],
                                      refill_fraction_numerator_mb=evidence['refill_after_mb'],
                                      refill_reason='refill_full', booking_preview='refill_full',
                                      observed_at=evidence['observed_at'])
                        write_json(STATE / 'last-confirmed-refill.json', evidence)
                    elif booking_result in {'unknown_no_retry', 'prior_transaction_or_lock'}:
                        result['booking_blocker'] = journal_blocker(config)
                interval = poll_interval(result)
                result['poll_target_seconds'] = interval
                # Supervisor uses completion time rather than the start of a slow read.
                result['heartbeat_at'] = datetime.now(timezone.utc).isoformat()
                result['watcher_pid'] = os.getpid()
                write_json(STATUS, result)
                record_cycle(result)
                warning, message = warning_for(result)
                if warning and warning != last_warning:
                    write_json(STATE / 'data-warning.json', dict(at=result['checked_at'], kind=warning, message=message))
                    try:
                        notify(message)
                    except OSError:
                        pass
                elif (not warning and result.get('status') == 'OBSERVING'
                      and result.get('account_verified') is True
                      and result.get('tariff_matches') is True
                      and result.get('booking_preview') in {'refill_full', 'would_book_free_1gb', 'free_offer_not_verified'}):
                    warning_path = STATE / 'data-warning.json'
                    try:
                        if warning_path.exists():
                            prior = json.loads(warning_path.read_text(encoding='utf-8'))
                            if prior.get('kind') != 'resolved':
                                write_json(warning_path, dict(at=result['checked_at'], kind='resolved',
                                                              previous_kind=prior.get('kind')))
                    except (OSError, ValueError):
                        pass
                last_warning = warning
                available = (result.get('refill_available') is True and result.get('tariff_matches') is True
                             and result.get('booking_blocker') is None and not enabled)
                if available and not notified:
                    # Durable local notice plus Windows notification sound. No external messaging.
                    write_json(STATE / 'refill-notice.json', dict(at=result['checked_at'], message=result['notice']))
                    import winsound
                    winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                    notify()
                notified = available
                if args.once or args.configured_setup:
                    return 0 if result['status'] == 'OBSERVING' else 2
                await asyncio.sleep(max(0, interval - (asyncio.get_running_loop().time() - started)))
        finally:
            await context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--setup', action='store_true', help='Interactive browser setup')
    mode.add_argument('--configured-setup', action='store_true', help='Validate existing configuration/session and DPAPI login without dialogs')
    mode.add_argument('--service', action='store_true', help='Run configured monitoring with bounded session renewal')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0
    except Blocked as exc:
        STATE.mkdir(parents=True, exist_ok=True)
        write_json(STATUS, {**report_base(), 'status': 'BLOCKED', 'reason': str(exc)})
        return 2
    except Exception:
        STATE.mkdir(parents=True, exist_ok=True)
        write_json(STATUS, {**report_base(), 'status': 'BLOCKED', 'reason': 'setup_or_browser_failed'})
        return 2


if __name__ == '__main__':
    sys.exit(main())
