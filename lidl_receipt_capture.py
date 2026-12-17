"""Capture the observed official refill receipt, including transient messages.

No requests or clicks are issued here. The capture becomes active only when
the reserved booking button receives a real browser click.
"""
import uuid


RECEIPT_TEXT = 'Refill erfolgreich ausgeführt'
SLOT = '__lidl_refill_receipt_capture_v1__'

ARM = r'''(button, {token, slot, text}) => {
  const normalize = value => (value || '').normalize('NFC').replace(/\s+/g, ' ').trim();
  const visible = node => {
    if (!node.isConnected || !node.getClientRects().length) return false;
    for (let parent = node; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      if (style.display === 'none' || style.visibility === 'hidden' ||
          style.visibility === 'collapse' || Number(style.opacity) === 0) return false;
    }
    return true;
  };
  const present = () => {
    const boxes = document.querySelectorAll('#notification-box');
    if (boxes.length !== 1 || !visible(boxes[0])) return false;
    return [boxes[0], ...boxes[0].querySelectorAll('*')].some(
      node => visible(node) && (normalize(node.innerText) === text || normalize(node.textContent) === text));
  };
  if (present()) throw new Error('receipt_already_present');
  window[slot]?.dispose();
  const state = {token, clicked: false, observedAt: null, errorObserved: false};
  const scan = () => {
    if (!state.clicked) return;
    if ([...document.querySelectorAll('body *')].some(node =>
        normalize(node.textContent) === 'Ein Fehler ist aufgetreten' && visible(node))) {
      state.errorObserved = true;
    }
    if (!state.observedAt && present()) state.observedAt = new Date().toISOString();
  };
  const click = event => {
    if (!event.isTrusted) return;
    state.clicked = true;
    // Include synchronous click handlers before the next polling iteration.
    queueMicrotask(scan);
  };
  const observer = new MutationObserver(scan);
  observer.observe(document.documentElement, {
    childList: true, subtree: true, characterData: true,
    attributes: true, attributeFilter: ['class', 'style', 'hidden', 'aria-hidden']
  });
  button.addEventListener('click', click, true);
  state.scan = scan;
  state.dispose = () => { observer.disconnect(); button.removeEventListener('click', click, true); };
  window[slot] = state;
}'''


class ReceiptCapture:
    def __init__(self, page):
        self.page = page
        self.token = uuid.uuid4().hex

    async def arm(self, button):
        await button.evaluate(ARM, dict(token=self.token, slot=SLOT, text=RECEIPT_TEXT))

    async def read(self):
        return await self.page.evaluate('''({slot, token}) => {
          const value = window[slot];
          if (!value || value.token !== token) return {};
          value.scan();
          return {clicked: value.clicked, receipt_observed_at: value.observedAt,
                  error_observed: value.errorObserved};
        }''', dict(slot=SLOT, token=self.token))

    async def close(self):
        try:
            await self.page.evaluate('''({slot, token}) => {
              if (window[slot]?.token === token) {
                window[slot].dispose(); delete window[slot];
              }
            }''', dict(slot=SLOT, token=self.token))
        except Exception:
            # Navigation or a closed page invalidates the capture; it is not success.
            pass
