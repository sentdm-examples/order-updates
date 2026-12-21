from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
ORDERS_JS = ROOT / "order_updates" / "static" / "js" / "orders.js"
INDEX_HTML = ROOT / "order_updates" / "static" / "index.html"

ORDER_LIST = [
    {
        "id": "a",
        "number": "MAPLE-1042",
        "customerName": "Maria Lopez",
        "phone": "+14155550132",
        "summary": "Two pairs of running socks",
        "carrier": "UPS",
        "trackingNumber": "1Z999AA10123456784",
        "deliveryDate": None,
        "status": "confirmed",
        "channelMode": "auto",
        "trackingToken": "tok-a",
        "optedOut": False,
        "createdAt": "2026-12-01T10:00:00Z",
        "updatedAt": "2026-12-01T10:00:00Z",
        "latest": None,
    },
    {
        "id": "b",
        "number": "MAPLE-2087",
        "customerName": "Devon Carter",
        "phone": "+14155550199",
        "summary": "Canvas tote bag",
        "carrier": "USPS",
        "trackingNumber": "9400111899223856928099",
        "deliveryDate": None,
        "status": "delivered",
        "channelMode": "auto",
        "trackingToken": "tok-b",
        "optedOut": False,
        "createdAt": "2026-12-01T10:01:00Z",
        "updatedAt": "2026-12-01T10:01:00Z",
        "latest": None,
    },
    {
        "id": "c",
        "number": "MAPLE-3010",
        "customerName": "Priya Nair",
        "phone": "+14155550144",
        "summary": "Wool scarf",
        "carrier": "UPS",
        "trackingNumber": None,
        "deliveryDate": None,
        "status": "shipped",
        "channelMode": "auto",
        "trackingToken": "tok-c",
        "optedOut": False,
        "createdAt": "2026-12-01T10:02:00Z",
        "updatedAt": "2026-12-01T10:02:00Z",
        "latest": {
            "id": "m-1",
            "orderId": "c",
            "kind": "shipped",
            "template": "order_shipped_tracking",
            "requestedChannel": "auto",
            "status": "failed",
            "finalChannel": None,
            "rerouted": False,
            "attempts": [],
            "body": None,
            "reason": None,
            "createdAt": "2026-12-01T10:02:00Z",
            "updatedAt": "2026-12-01T10:02:00Z",
        },
    },
]

FAKE_DOM = """
class FakeNode {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attrs = {};
    this.listeners = {};
    this.className = '';
    this.style = { setProperty() {} };
    this._text = '';
  }
  set textContent(value) {
    this.children = [];
    this._text = String(value);
  }
  get textContent() {
    const childText = this.children.map((child) => (typeof child === 'string' ? child : child.textContent));
    return this._text + childText.join('');
  }
  append(...nodes) {
    for (const node of nodes) {
      this.children.push(node);
      this._text = '';
    }
  }
  setAttribute(name, value) {
    this.attrs[name] = value;
  }
  addEventListener(type, fn) {
    (this.listeners[type] ??= []).push(fn);
  }
}
globalThis.document = {
  createElement: (tag) => new FakeNode(tag),
  createElementNS: (_ns, tag) => new FakeNode(tag),
};
"""

CONTEXT = "const context = { labels: new Map(), pending: new Set(), onAdvance() {}, onDetails() {} };"


def run_node_probe(body: str) -> dict[str, object]:
    probe = f"""
import * as orders from {json.dumps(ORDERS_JS.as_uri())};
{FAKE_DOM}
const orderList = {json.dumps(ORDER_LIST)};
{body}
"""
    try:
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", probe], capture_output=True, text=True, check=True, timeout=30
        )
    except FileNotFoundError:
        pytest.skip("node is not installed")
    result: dict[str, object] = json.loads(completed.stdout.strip().splitlines()[-1])
    return result


def test_search_matches_orders() -> None:
    result = run_node_probe(
        """
const queries = [
  ['1042', [true, false, false]],
  ['maple-1042', [true, false, false]],
  ['  mArIa   lOpEz  ', [true, false, false]],
  ['0132', [true, false, false]],
  ['(415) 555-0132', [true, false, false]],
  ['1z999aa1', [true, false, false]],
  ['nair', [false, false, true]],
  ['lopez0132', [false, false, false]],
  ['no-such-order', [false, false, false]],
  ['   ', [true, true, true]],
  ['', [true, true, true]],
];
const hasSearch = typeof orders.matchesSearch === 'function';
const search = (query) => orderList.map((order) => orders.matchesSearch(order, query));
const matches = hasSearch ? queries.map(([query]) => search(query)) : null;
const expected = queries.map(([, value]) => value);
console.log(JSON.stringify({ hasSearch, expected, matches }));
"""
    )
    assert result["hasSearch"] is True
    assert result["matches"] == result["expected"]


def test_count_orders_reflects_search() -> None:
    result = run_node_probe(
        """
const counts = {
  countAll: orders.countOrders(orderList),
  countEmpty: orders.countOrders(orderList, ''),
  countSpaces: orders.countOrders(orderList, '   '),
  countNumber: orders.countOrders(orderList, '1042'),
  countPhone: orders.countOrders(orderList, '(415) 555-0132'),
  countMixed: orders.countOrders(orderList, 'lopez0132'),
  countName: orders.countOrders(orderList, 'nair'),
};
console.log(JSON.stringify(counts));
"""
    )
    all_counts = {"open": 2, "transit": 1, "delivered": 1, "attention": 1}
    one_match = {"open": 1, "transit": 0, "delivered": 0, "attention": 0}
    assert result["countAll"] == all_counts
    assert result["countEmpty"] == all_counts
    assert result["countSpaces"] == all_counts
    assert result["countNumber"] == one_match
    assert result["countPhone"] == one_match
    assert result["countMixed"] == {"open": 0, "transit": 0, "delivered": 0, "attention": 0}
    assert result["countName"] == {"open": 1, "transit": 1, "delivered": 0, "attention": 1}


def test_render_orders_combines_tab_and_search() -> None:
    result = run_node_probe(
        f"""
{CONTEXT}
const container = new FakeNode('div');
orders.renderOrders(container, orderList, 'open', context, false, 'nair');
const openNair = container.textContent;
orders.renderOrders(container, orderList, 'delivered', context, false, 'nair');
const deliveredNair = container.textContent;
orders.renderOrders(container, orderList, 'open', context, false, '1042');
const openNumber = container.textContent;
console.log(JSON.stringify({{ openNair, deliveredNair, openNumber }}));
"""
    )
    assert "MAPLE-3010" in result["openNair"]
    assert "MAPLE-1042" not in result["openNair"]
    assert "No orders match" in result["deliveredNair"]
    assert "MAPLE-1042" in result["openNumber"]
    assert "MAPLE-2087" not in result["openNumber"]


def test_render_orders_empty_states() -> None:
    result = run_node_probe(
        f"""
{CONTEXT}
const container = new FakeNode('div');
orders.renderOrders(container, orderList, 'all', context, false, 'no-such-order');
const noMatch = container.textContent;
const noTransit = orderList.filter((order) => order.status !== 'shipped');
orders.renderOrders(container, noTransit, 'transit', context, false);
const emptyTab = container.textContent;
orders.renderOrders(container, noTransit, 'attention', context, false, '   ');
const spaceTab = container.textContent;
console.log(JSON.stringify({{ noMatch, emptyTab, spaceTab }}));
"""
    )
    assert "No orders match" in result["noMatch"]
    assert "No orders yet" not in result["noMatch"]
    assert "Nothing is in transit" in result["emptyTab"]
    assert "No orders match" not in result["emptyTab"]
    assert "Nothing needs attention" in result["spaceTab"]
    assert "No orders match" not in result["spaceTab"]


def test_bind_search_handles_input_and_escape() -> None:
    result = run_node_probe(
        """
const hasBind = typeof orders.bindSearch === 'function';
const outcome = { hasBind };
if (hasBind) {
  const input = {
    value: '',
    listeners: {},
    addEventListener(type, fn) {
      (this.listeners[type] ??= []).push(fn);
    },
  };
  const seen = [];
  orders.bindSearch(input, (value) => seen.push(value));
  input.value = ' 1042 ';
  input.listeners.input[0]();
  outcome.afterInput = seen.slice();
  const escape = {
    key: 'Escape',
    prevented: false,
    preventDefault() {
      this.prevented = true;
    },
  };
  input.value = '1042';
  input.listeners.keydown[0](escape);
  outcome.afterEscape = { seen: seen.slice(), value: input.value, prevented: escape.prevented };
  const other = {
    key: 'ArrowDown',
    prevented: false,
    preventDefault() {
      this.prevented = true;
    },
  };
  input.value = 'keep';
  input.listeners.keydown[0](other);
  outcome.afterOther = { seen: seen.slice(), value: input.value, prevented: other.prevented };
}
console.log(JSON.stringify(outcome));
"""
    )
    assert result["hasBind"] is True
    assert result["afterInput"] == [" 1042 "]
    assert result["afterEscape"] == {"seen": [" 1042 ", ""], "value": "", "prevented": True}
    assert result["afterOther"] == {"seen": [" 1042 ", ""], "value": "keep", "prevented": False}


def test_view_state_preserves_query_across_tabs() -> None:
    result = run_node_probe(
        f"""
{CONTEXT}
const hasState = typeof orders.createViewState === 'function';
const outcome = {{ hasState }};
if (hasState) {{
  const state = orders.createViewState();
  outcome.initial = {{ tab: state.tab, query: state.query }};
  state.query = 'nair';
  state.tab = 'open';
  outcome.afterSelect = {{ tab: state.tab, query: state.query }};
  const container = new FakeNode('div');
  orders.renderOrders(container, orderList, state.tab, context, false, state.query);
  outcome.openNair = container.textContent;
  state.tab = 'delivered';
  outcome.afterTab = {{ tab: state.tab, query: state.query }};
  orders.renderOrders(container, orderList, state.tab, context, false, state.query);
  outcome.deliveredNair = container.textContent;
  state.query = '';
  outcome.afterClear = {{ tab: state.tab, query: state.query }};
  orders.renderOrders(container, orderList, state.tab, context, false, state.query);
  outcome.deliveredAll = container.textContent;
}}
console.log(JSON.stringify(outcome));
"""
    )
    assert result["hasState"] is True
    assert result["initial"] == {"tab": "all", "query": ""}
    assert result["afterSelect"] == {"tab": "open", "query": "nair"}
    assert "MAPLE-3010" in result["openNair"]
    assert "MAPLE-1042" not in result["openNair"]
    assert result["afterTab"] == {"tab": "delivered", "query": "nair"}
    assert "No orders match" in result["deliveredNair"]
    assert result["afterClear"] == {"tab": "delivered", "query": ""}
    assert "MAPLE-2087" in result["deliveredAll"]
    assert "No orders match" not in result["deliveredAll"]


def test_dashboard_has_labelled_search_box() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    label = re.search(r'<label[^>]*\bfor="order-search"[^>]*>([^<]+)</label>', html)
    assert label is not None
    assert label.group(1).strip()
    field = re.search(r'<input[^>]*\bid="order-search"[^>]*>', html)
    assert field is not None
    assert 'type="search"' in field.group(0)
