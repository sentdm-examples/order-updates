import { api, errorMessage } from './api.js';
import { $, h, toast } from './dom.js';
import { initDetails } from './details.js';
import { initNewOrder } from './new-order.js';
import { bindSearch, countOrders, createViewState, renderOrders, TABS } from './orders.js';
import { renderReadiness } from './readiness.js';

const REFRESH_MS = 4000;

/** @type {import('./orders.js').Order[]} */
let orders = [];
const state = createViewState();
let signature = '';
let firstRender = true;
/** @type {Set<string>} */
const pending = new Set();
/** @type {Map<string, string>} */
const labels = new Map();
/** @type {((order: import('./orders.js').Order) => void) | null} */
let openDetails = null;

const list = $('#orders');
const tabsNode = $('#tabs');
const searchInput = /** @type {HTMLInputElement} */ ($('#order-search'));

const context = {
  labels,
  pending,
  onAdvance: advance,
  /** @param {import('./orders.js').Order} order */
  onDetails: (order) => openDetails?.(order),
};

function render() {
  const counts = countOrders(orders, state.query);
  $('#stat-open').textContent = String(counts.open);
  $('#stat-transit').textContent = String(counts.transit);
  $('#stat-delivered').textContent = String(counts.delivered);
  $('#stat-attention').textContent = String(counts.attention);
  $('#stat-attention-card').classList.toggle('hot', counts.attention > 0);
  renderOrders(list, orders, state.tab, context, firstRender, state.query);
  firstRender = false;
}

function renderTabs() {
  tabsNode.textContent = '';
  for (const entry of TABS) {
    const button = h('button', { type: 'button', 'aria-pressed': String(entry.id === state.tab), class: entry.id === state.tab ? 'on' : '', text: entry.label, onclick: () => selectTab(entry.id) });
    tabsNode.append(button);
  }
}

/** @param {string} id */
function selectTab(id) {
  state.tab = id;
  renderTabs();
  firstRender = true;
  render();
}

/** @param {import('./orders.js').Order} updated */
function applyOrder(updated) {
  orders = orders.map((order) => (order.id === updated.id ? updated : order));
  signature = JSON.stringify(orders);
  render();
}

/**
 * @param {import('./orders.js').Order} order
 * @param {string} status
 */
async function advance(order, status) {
  pending.add(order.id);
  render();
  try {
    applyOrder(await api(`/api/admin/orders/${encodeURIComponent(order.id)}/status`, { method: 'POST', body: { status } }));
  } catch (error) {
    toast(errorMessage(error));
  } finally {
    pending.delete(order.id);
    render();
  }
}

async function refresh() {
  try {
    const next = await api('/api/admin/orders');
    const nextSignature = JSON.stringify(next);
    if (nextSignature !== signature) {
      signature = nextSignature;
      orders = next;
      render();
    }
  } catch (error) {
    if (signature === '') list.replaceChildren(h('p', { class: 'alert-error', role: 'alert', text: errorMessage(error) }));
  }
}

function shouldPoll() {
  return document.visibilityState === 'visible' && !document.querySelector('dialog[open]');
}

async function start() {
  const session = await api('/api/admin/session').catch(() => ({ required: false, signedIn: true }));
  if (session.required && !session.signedIn) {
    window.location.replace('/login');
    return;
  }
  const config = await api('/api/config');
  for (const kind of config.kinds) labels.set(kind.kind, kind.label);

  $('#business').textContent = config.businessName;
  document.title = `${config.businessName} order updates`;
  const mode = $('#mode');
  mode.textContent = config.sandbox ? 'Sandbox' : 'Live';
  mode.className = `mode ${config.sandbox ? 'sandbox' : 'live'}`;
  mode.title = config.sandbox ? 'Sandbox mode. Nothing is delivered to a phone.' : 'Live mode. Texts are delivered to real phones.';

  if (session.required) {
    const signOut = $('#signout');
    signOut.hidden = false;
    signOut.addEventListener('click', async () => {
      try {
        await api('/api/admin/logout', { method: 'POST' });
        window.location.assign('/login');
      } catch (error) {
        toast(errorMessage(error));
      }
    });
  }

  const openNew = initNewOrder(config, refresh);
  $('#new-order').addEventListener('click', openNew);
  bindSearch(searchInput, (value) => {
    state.query = value;
    render();
  });
  openDetails = initDetails(labels, applyOrder);

  renderTabs();
  api('/api/admin/readiness').then(
    (data) => renderReadiness($('#readiness-body'), data),
    () => renderReadiness($('#readiness-body'), null),
  );
  await refresh();

  window.setInterval(() => {
    if (shouldPoll()) refresh();
  }, REFRESH_MS);
  document.addEventListener('visibilitychange', () => {
    if (shouldPoll()) refresh();
  });
}

start().catch((error) => {
  list.replaceChildren(h('p', { class: 'alert-error', role: 'alert', text: errorMessage(error) }));
});
