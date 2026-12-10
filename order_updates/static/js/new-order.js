import { api, errorMessage } from './api.js';
import { $, closeOnBackdrop, h, replace, toast } from './dom.js';
import { firstName } from './format.js';
import { COUNTRY_OPTIONS, normalizePhone } from './phone.js';

const MODES = [
  { value: 'auto', title: 'Auto', badge: 'Recommended', text: 'Sent picks the best channel for each customer and reroutes the text to another channel if the first one fails.' },
  { value: 'sms', title: 'SMS only', text: 'A pinned channel never falls back. If SMS fails, the update fails.' },
  { value: 'whatsapp', title: 'WhatsApp only', text: 'A pinned channel never falls back. If WhatsApp fails, the update fails.' },
  { value: 'rcs', title: 'RCS only', text: 'A pinned channel never falls back. If RCS fails, the update fails.' },
];

/** @param {string} id @param {string} label @param {string} type @param {Record<string, unknown>} [extra] */
const field = (id, label, type, extra = {}) => h('label', { for: id }, label, h('input', { id, name: id, type, ...extra }));

/** Makes a UUID. `crypto.randomUUID` is missing when the page is served over plain HTTP. */
function newRequestKey() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  return hex.replace(/^(.{8})(.{4})(.{4})(.{4})/, '$1-$2-$3-$4-');
}

/**
 * Renders a template preview as a green bubble with highlighted variables.
 * @param {string} template
 * @param {Record<string, string>} values
 */
function bubble(template, values) {
  const parts = template.split(/\{(\w+)\}/);
  return h(
    'div',
    { class: 'bubble' },
    parts.map((part, index) => (index % 2 === 1 ? h('span', { class: 'var', text: values[part] || part.replaceAll('_', ' ') }) : part)),
  );
}

/**
 * @param {{ carriers: string[], kinds: { kind: string, preview: string }[] }} config
 * @param {() => void} onCreated
 */
export function initNewOrder(config, onCreated) {
  const dialog = /** @type {HTMLDialogElement} */ ($('#order-dialog'));
  const body = $('#order-body');
  closeOnBackdrop(dialog);
  $('#order-close').addEventListener('click', () => dialog.close());

  const defaultCode = COUNTRY_OPTIONS.some((option) => option.code === config.defaultCountryCode) ? config.defaultCountryCode : '+1';
  const confirmation = config.kinds.find((kind) => kind.kind === 'confirmed')?.preview ?? '';
  const sampleNumber = `${config.businessName.split(/\s+/).map((word) => word[0]).join('').slice(0, 3).toUpperCase() || 'ORD'}-10042`;
  const preview = h('div', { class: 'preview', 'aria-live': 'polite' });
  const error = h('p', { class: 'alert-error', role: 'alert', hidden: true });
  const submit = /** @type {HTMLButtonElement} */ (h('button', { type: 'submit', class: 'btn btn-primary' }, 'Create order'));

  const form = h(
    'form',
    { class: 'form', novalidate: true },
    field('customerName', 'Customer name', 'text', { autocomplete: 'off', placeholder: 'Maria Lopez', required: true, maxlength: 120 }),
    h(
      'div',
      { class: 'group' },
      h('label', { for: 'phone' }, 'Mobile number'),
      h(
        'div',
        { class: 'phone-field' },
        h('select', { id: 'countryCode', 'aria-label': 'Country code' }, COUNTRY_OPTIONS.map((option) => h('option', { value: option.code, text: option.label, selected: option.code === defaultCode }))),
        h('input', { id: 'phone', name: 'phone', type: 'tel', inputmode: 'tel', autocomplete: 'off', placeholder: 'Mobile number', required: true }),
      ),
    ),
    field('summary', 'Order summary', 'text', { autocomplete: 'off', placeholder: 'Two pairs of running socks', required: true, maxlength: 200 }),
    h(
      'div',
      { class: 'form-row' },
      h('label', { for: 'carrier' }, 'Carrier', h('select', { id: 'carrier', name: 'carrier' }, config.carriers.map((carrier) => h('option', { value: carrier, text: carrier })))),
      field('trackingNumber', 'Tracking number', 'text', { autocomplete: 'off', placeholder: 'Optional', spellcheck: false }),
    ),
    field('deliveryDate', 'Expected delivery date', 'date'),
    h(
      'fieldset',
      {},
      h('legend', {}, 'Channel mode'),
      h(
        'div',
        { class: 'modes' },
        MODES.map((mode, index) =>
          h(
            'label',
            { class: `mode-card ${index === 0 ? 'wide' : ''}`.trim() },
            h('input', { type: 'radio', name: 'channelMode', value: mode.value, checked: index === 0 }),
            h('strong', {}, mode.title, mode.badge ? h('span', { class: 'pill info plain', text: mode.badge }) : null),
            h('span', { text: mode.text }),
          ),
        ),
      ),
    ),
    h('div', { class: 'group' }, h('span', {}, 'Confirmation text'), preview, h('small', {}, 'This is sent to the customer as soon as you create the order.')),
    error,
    h('div', { class: 'nav' }, h('button', { type: 'button', class: 'btn btn-ghost', onclick: () => dialog.close() }, 'Cancel'), submit),
  );
  replace(body, form);
  let idempotencyKey = '';

  /** @param {string} id */
  const input = (id) => /** @type {HTMLInputElement} */ (form.querySelector(`#${id}`));

  const updatePreview = () => {
    const name = firstName(input('customerName').value);
    replace(preview, bubble(confirmation, { customer_name: name, order_number: sampleNumber }));
  };
  form.addEventListener('input', updatePreview);
  updatePreview();

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    error.hidden = true;
    const phone = normalizePhone(input('phone').value, /** @type {HTMLSelectElement} */ (form.querySelector('#countryCode')).value);
    const name = input('customerName').value.trim();
    const summary = input('summary').value.trim();
    const problem = !name ? 'Enter the customer name.' : !phone ? 'Enter a valid mobile number. Pick the country code, or start the number with + and its country code.' : !summary ? 'Enter a short order summary.' : null;
    if (problem) {
      error.textContent = problem;
      error.hidden = false;
      return;
    }
    submit.disabled = true;
    try {
      const mode = /** @type {HTMLInputElement} */ (form.querySelector('input[name="channelMode"]:checked')).value;
      const order = await api('/api/admin/orders', {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey },
        body: {
          customerName: name,
          phone,
          summary,
          carrier: /** @type {HTMLSelectElement} */ (form.querySelector('#carrier')).value,
          trackingNumber: input('trackingNumber').value.trim() || undefined,
          deliveryDate: input('deliveryDate').value || undefined,
          channelMode: mode,
        },
      });
      dialog.close();
      toast(`Order ${order.number} was created and its confirmation is on the way.`);
      onCreated();
    } catch (err) {
      error.textContent = errorMessage(err);
      error.hidden = false;
    } finally {
      submit.disabled = false;
    }
  });

  return () => {
    idempotencyKey = newRequestKey();
    /** @type {HTMLFormElement} */ (form).reset();
    error.hidden = true;
    updatePreview();
    dialog.showModal();
    input('customerName').focus();
  };
}
