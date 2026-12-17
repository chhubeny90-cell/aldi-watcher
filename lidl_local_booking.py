'''Local Lidl browser booking transaction. The caller must supply verified evidence.'''
from datetime import datetime, timezone
from core.database import RechargeLockedError


async def execute_refill(db, account_key, read, locate, confirm, evidence=None, *, prepare=None):
    '''Revalidate under the account lock; never retry a click or an unknown outcome.'''
    try:
        with db.account_lock('lidlconnect', account_key):
            if db.get_blocking_recharges('lidlconnect', account_key):
                return 'prior_transaction_or_lock'
            before = await read()
            if before.get('booking_preview') != 'would_book_free_1gb':
                return 'not_eligible'
            button = await locate()
            if button is None:
                return 'button_unverified'
            rid = db.begin_recharge('lidlconnect', account_key, recent_success_guard_seconds=60)
            if evidence is not None:
                evidence.update(recharge_id=rid, refill_before_mb=before.get('refill_tile_display_mb'),
                                attempted_at=datetime.now(timezone.utc).isoformat())
            stage = 'prepare'
            try:
                if prepare is not None:
                    await prepare(button)
                stage = 'click'
                await button.click(timeout=5000)
                if evidence is not None:
                    evidence['click_completed'] = True
                stage = 'confirm'
                post = await confirm()
                if not (
                    post.get('status') == 'OBSERVING'
                    and post.get('account_verified') is True
                    and post.get('tariff_matches') is True
                    and post.get('booking_preview') == 'refill_full'
                    and post.get('refill_fraction_numerator_mb') == 1000
                    and post.get('refill_fraction_denominator_mb') == 1000
                    and post.get('fresh_provider_receipt') is True
                ):
                    db.set_recharge_status(rid, 'UNKNOWN', 'confirmation_not_verified')
                    return 'unknown_no_retry'
                db.set_recharge_status(rid, 'SUCCESS')
                if evidence is not None:
                    evidence.update(refill_after_mb=post['refill_fraction_numerator_mb'],
                                    fresh_provider_receipt=True,
                                    receipt_observed_at=post.get('receipt_observed_at'),
                                    confirmation_text=post.get('confirmation_text'),
                                    observed_at=post.get('observed_at'))
                return 'success'
            except Exception as exc:
                if evidence is not None:
                    evidence['failure_stage'] = stage
                    evidence['failure_type'] = type(exc).__name__
                # The click might have reached Lidl even if the browser reports an error.
                db.set_recharge_status(rid, 'UNKNOWN', 'booking_outcome_unverified')
                return 'unknown_no_retry'
    except RechargeLockedError:
        return 'prior_transaction_or_lock'
    except Exception:
        return 'booking_blocked'
