// order-card.js: a Web Component widget with no build step.
//
// The agent calls the `order_card` tool (declared in order-card.tools.json beside this file).
// Loquent renders <order-card> for the call and sets three properties on it:
//   args         the call's arguments: {message, key?}
//   answer       the stored answer once the order is decided, else undefined
//   interactive  false while a run is going, once answered, or when not the latest widget
// The element answers by dispatching an `lq-answer` CustomEvent whose detail is the answer,
// `{values: {decision}}`, which the server checks against the schema in the .tools.json.
// Loquent assigns the properties after the element is created and connected, so render from
// the setters (as here), not from connectedCallback.
//
// Theme tokens (--lq-*) are CSS custom properties, so they inherit into the shadow root: the
// card follows every theme and the user's accent with no extra work. The card exposes
// part="card" so page CSS can still reach it: [data-widget="order_card"] order-card::part(card).

const TAG = "order-card";

const STYLE = `
  :host {
    display: block;
    color: var(--lq-text);
    font-family: var(--lq-font-body);
    font-size: var(--lq-text-base);
    line-height: var(--lq-leading-normal);
  }
  [part="card"] {
    display: grid;
    gap: var(--lq-space-3);
    border-radius: var(--lq-radius-md);
  }
  [part="card"]:focus-visible {
    outline: 2px solid var(--lq-focus-ring);
    outline-offset: 4px;
  }
  .eyebrow {
    margin: 0;
    color: var(--lq-text-muted);
    font-size: var(--lq-text-xs);
    font-weight: var(--lq-weight-semibold);
    letter-spacing: 0.06em;
    text-transform: uppercase;
  }
  .summary {
    margin: 0;
    padding: var(--lq-space-3) var(--lq-space-4);
    border: 1px solid var(--lq-border);
    border-radius: var(--lq-radius-md);
    background: var(--lq-bg-subtle);
    font-weight: var(--lq-weight-medium);
  }
  .footer {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--lq-space-2) var(--lq-space-4);
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--lq-space-2);
  }
  button {
    min-height: 36px;
    padding: var(--lq-space-2) var(--lq-space-5);
    border: 1px solid var(--lq-border-strong);
    border-radius: var(--lq-radius-md);
    background: var(--lq-surface);
    color: var(--lq-text);
    font: inherit;
    font-weight: var(--lq-weight-medium);
    cursor: pointer;
    transition: background var(--lq-duration-fast) var(--lq-ease), border-color var(--lq-duration-fast) var(--lq-ease);
  }
  button:hover:not(:disabled) {
    border-color: var(--lq-text-muted);
  }
  button.approve {
    border-color: var(--lq-accent);
    background: var(--lq-accent);
    color: var(--lq-accent-text);
  }
  button.approve:hover:not(:disabled) {
    border-color: var(--lq-accent-hover);
    background: var(--lq-accent-hover);
  }
  button:focus-visible {
    outline: 2px solid var(--lq-focus-ring);
    outline-offset: 2px;
  }
  button:disabled {
    cursor: not-allowed;
    opacity: 0.55;
  }
  .status {
    margin: 0;
    color: var(--lq-text-muted);
    font-size: var(--lq-text-sm);
    font-weight: var(--lq-weight-medium);
  }
  .status[data-decision="approve"] {
    color: var(--lq-success);
  }
  .status[data-decision="reject"] {
    color: var(--lq-danger);
  }
`;

class OrderCard extends HTMLElement {
  #args = {};
  #answer = undefined;
  #interactive = false;

  constructor() {
    super();
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>${STYLE}</style>
      <div part="card" tabindex="-1" role="group" aria-labelledby="eyebrow">
        <p class="eyebrow" id="eyebrow">Order</p>
        <p class="summary"></p>
        <div class="footer">
          <div class="actions" role="group" aria-label="Decide on this order">
            <button type="button" class="approve" data-decision="approve">Approve</button>
            <button type="button" class="reject" data-decision="reject">Reject</button>
          </div>
          <!-- Always in the DOM, so screen readers announce the decision when its text changes. -->
          <p class="status" role="status"></p>
        </div>
      </div>`;
    root.addEventListener("click", (e) => {
      const button = e.target instanceof Element ? e.target.closest("button[data-decision]") : null;
      if (!button || button.disabled || !this.#interactive) return;
      // Set from the schema's enum: "approve" or "reject".
      const decision = button.dataset.decision === "approve" ? "approve" : "reject";
      // The buttons are disabled while the answer is sent: keep focus in the card (a group
      // named "Order"), not lost to the page. The status region announces the decision once
      // it is stored.
      root.querySelector('[part="card"]').focus();
      this.dispatchEvent(new CustomEvent("lq-answer", { detail: { values: { decision } }, bubbles: true, composed: true }));
    });
  }

  set args(v) {
    this.#args = v && typeof v === "object" ? v : {};
    this.#render();
  }
  get args() {
    return this.#args;
  }
  set answer(v) {
    this.#answer = v;
    this.#render();
  }
  get answer() {
    return this.#answer;
  }
  set interactive(v) {
    this.#interactive = v === true;
    this.#render();
  }
  get interactive() {
    return this.#interactive;
  }

  #render() {
    const root = this.shadowRoot;
    const message = typeof this.#args.message === "string" ? this.#args.message : "";
    // textContent, never innerHTML: the message comes from the model.
    root.querySelector(".summary").textContent = message;
    const decision = this.#answer?.values?.decision;
    for (const b of root.querySelectorAll("button")) b.disabled = !this.#interactive;
    const status = root.querySelector(".status");
    const text = decision === "approve" ? "Approved" : decision === "reject" ? "Rejected" : "";
    // Only the text changes (and only when it differs), so it is announced once.
    if (status.textContent !== text) status.textContent = text;
    if (decision) status.dataset.decision = decision;
    else delete status.dataset.decision;
  }
}

export default function setup(lq) {
  if (!customElements.get(TAG)) customElements.define(TAG, OrderCard);
  lq.registerWidget("order_card", TAG);
}
