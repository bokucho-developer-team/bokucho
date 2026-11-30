// model_settings.js -- the translator interfaces: a list of the ones set up,
// and the chosen one's connection and request settings edited in place.

import { el, labelControl, setChildren, uniqueId } from "../dom.js";
import { confirmDialog } from "../confirm.js";
import { icon } from "../image_editor/icons.js";
import { providerMark } from "../provider_icons.js";

const THINKING_LEVELS = ["none", "low", "medium", "high", "xhigh", "max"];
const THINKING_LABELS = {
  none: "Off",
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra high",
  max: "Max",
};
// The dropdown entry that hands the model name back to a text field.
const MODEL_CUSTOM = "__custom__";
// The selection while the editor holds an interface that is not saved yet.
const NEW_INTERFACE = "__new__";

// A new interface starts from these, the same values the backend fills in.
// An unset temperature or thinking level leaves the choice to the provider.
const PARAMETER_DEFAULTS = {
  rpm: 0,
  tpm: 0,
  rpd: 0,
  batch_size: 20,
  max_request_tokens: 10240,
  context_units: 3,
  concurrency: 1,
};

// The backend's bounds for each request setting; every count is a whole number.
const PARAMETER_BOUNDS = {
  rpm: { min: 0, max: null, whole: true },
  tpm: { min: 0, max: null, whole: true },
  rpd: { min: 0, max: null, whole: true },
  batch_size: { min: 0, max: null, whole: true },
  max_request_tokens: { min: 0, max: null, whole: true },
  context_units: { min: 0, max: null, whole: true },
  concurrency: { min: 1, max: 16, whole: true },
  temperature: { min: 0, max: 2, whole: false },
};

export async function storedApiKeysText(bridge, item) {
  if (!item || item.credential_count === 0) return "";
  const result = await bridge.provider_interface_keys(item.id);
  return result.api_keys.join("\n");
}

function firstApiKey(value) {
  for (const line of value.split("\n")) {
    for (const part of line.split(",")) {
      const key = part.trim();
      if (key) return key;
    }
  }
  return "";
}

export function sameAddress(first, second) {
  const endpoint = (value) => (value ?? "").trim().replace(/\/+$/, "").toLowerCase();
  return endpoint(first) === endpoint(second);
}

function addressHost(address) {
  if (!address) return null;
  try {
    return new URL(address).host;
  } catch {
    return null;
  }
}

export function createApiKeyModelLookup(loadModels, delay = 500) {
  let pending = null;
  return (value) => {
    if (pending !== null) clearTimeout(pending);
    pending = null;
    const key = firstApiKey(value);
    if (!key) return;
    pending = setTimeout(() => {
      pending = null;
      loadModels(key);
    }, delay);
  };
}

// Interfaces are listed in the order their providers are offered; within one
// provider they keep the order they were added in.
export function orderedInterfaces(providers, interfaces) {
  const rank = new Map(providers.map((provider, index) => [provider.key, index]));
  const rankOf = (item) => rank.get(item.provider) ?? rank.size;
  return [...interfaces].sort((first, second) => rankOf(first) - rankOf(second));
}

export function parameterFields(item) {
  const fields = {};
  for (const [key, fallback] of Object.entries(PARAMETER_DEFAULTS)) {
    fields[key] = String(item?.[key] ?? fallback);
  }
  fields.temperature = item?.temperature == null ? "" : String(item.temperature);
  fields.thinking_level = item?.thinking_level ?? "";
  return fields;
}

// A blank count is zero, except concurrency, where one request at a time is
// the least there is.
export function parameterValues(fields) {
  const values = {};
  for (const key of Object.keys(PARAMETER_DEFAULTS)) {
    const text = fields[key].trim();
    values[key] = text === "" ? (key === "concurrency" ? 1 : 0) : Number(text);
  }
  values.temperature = fields.temperature.trim() === "" ? null : Number(fields.temperature);
  values.thinking_level = fields.thinking_level || null;
  return values;
}

// The first request setting the backend would refuse, with its bounds. A blank
// field takes its default, so it is never the problem.
export function parameterProblem(fields) {
  for (const [key, bounds] of Object.entries(PARAMETER_BOUNDS)) {
    const text = fields[key].trim();
    if (text === "") continue;
    const value = Number(text);
    const whole = !bounds.whole || Number.isInteger(value);
    const inRange = value >= bounds.min && (bounds.max === null || value <= bounds.max);
    if (!whole || !inRange) return { key, ...bounds };
  }
  return null;
}

function isFormControl(node) {
  return ["INPUT", "SELECT", "TEXTAREA"].includes(node.tagName);
}

function field(label, control, hint = null) {
  const caption = isFormControl(control)
    ? labelControl(el("label", { class: "settings-field-label", text: label }), control)
    : el("span", { class: "settings-field-label", text: label });
  return el("div", { class: "settings-field" }, [
    caption,
    control,
    hint ? el("span", { class: "field-hint", text: hint }) : null,
  ]);
}

function panel(title, children) {
  return el("section", { class: "settings-panel" }, [
    el("div", { class: "settings-panel-head", text: title }),
    el("div", { class: "settings-panel-body" }, children),
  ]);
}

function numberInput(min, step, max = null) {
  return el("input", { type: "number", min, max, step });
}

function presetFor(providers, key) {
  return (
    providers.find((provider) => provider.key === key) ??
    { key, label: key, base_url: null }
  );
}

export function mount(container, ctx) {
  const screen = new ModelSettingsScreen(ctx);
  container.replaceChildren(screen.element);
  const refresh = () => screen.refresh();
  refresh().catch((error) => ctx.showError(error));
  return {
    refresh,
    unmount: () => screen.editor.lookUpModels(""),
    confirmDiscard: () =>
      screen.confirmDiscard(
        ctx.t("ModelSettings", "The Model screen has unsaved changes. Discard them?"),
      ),
  };
}

// The model list is a menu of whatever the provider reports, with a last
// entry for the models it does not: a preview id, or an endpoint with no
// catalogue at all. It is one split button: the value half opens the menu of
// what the provider reported, the chevron half re-asks the provider first.
class ModelPicker {
  constructor(ctx, onFetch, onChange) {
    const { t } = ctx;
    this.ctx = ctx;
    this.onChange = onChange;
    this.selected = MODEL_CUSTOM;
    this.value = el("span", { class: "model-split-value mono" });
    this.trigger = el("button", {
      class: "model-split-primary",
      type: "button",
      "aria-haspopup": "menu",
      "aria-expanded": "false",
      onClick: () => this.setMenuOpen(this.menu.hidden),
    }, [this.value]);
    this.fetchButton = el("button", {
      class: "model-split-toggle",
      type: "button",
      "aria-haspopup": "menu",
      "aria-expanded": "false",
      title: t("ModelSettings", "Fetch models"),
      "aria-label": t("ModelSettings", "Fetch models"),
      onClick: onFetch,
    }, [icon("chevron")]);
    this.menu = el("div", { class: "model-menu", role: "menu", hidden: true });
    this.split = el("div", {
      class: "model-split-button",
      role: "group",
      "aria-label": t("ModelSettings", "Model name"),
    }, [this.trigger, this.fetchButton]);
    this.custom = el("input", {
      type: "text",
      autocomplete: "off",
      spellcheck: "false",
      class: "mono",
      placeholder: t("ModelSettings", "Model identifier"),
      hidden: true,
    });
    this.custom.addEventListener("input", () => this.onChange());
    // The menu sits in the field column, in flow, so it pushes the fields below
    // it down rather than spilling over them.
    this.element = el("div", { class: "model-field" }, [this.split, this.menu, this.custom]);
    this.element.addEventListener("keydown", (event) => this.onKeydown(event));
    // Leaving the control at all closes it, which covers a click outside as well
    // as tabbing past it.
    this.element.addEventListener("focusout", (event) => {
      if (!this.element.contains(event.relatedTarget)) this.setMenuOpen(false);
    });
  }

  current() {
    return this.selected === MODEL_CUSTOM ? this.custom.value.trim() : this.selected;
  }

  setMenuOpen(open) {
    this.menu.hidden = !open;
    this.split.classList.toggle("is-open", open);
    for (const half of [this.trigger, this.fetchButton]) {
      half.setAttribute("aria-expanded", String(open));
    }
    if (open) {
      const checked = this.menu.querySelector('[aria-checked="true"]');
      (checked ?? this.menu.firstElementChild)?.focus();
    }
  }

  choose(model) {
    this.selected = model;
    this.value.textContent =
      model === MODEL_CUSTOM ? this.ctx.t("ModelSettings", "Type a model name") : model;
    this.custom.hidden = model !== MODEL_CUSTOM;
    for (const item of this.menu.children) {
      item.setAttribute("aria-checked", String(item.dataset.model === model));
    }
    this.onChange();
  }

  moveFocus(step) {
    const items = [...this.menu.children];
    if (!items.length) return;
    const at = items.indexOf(document.activeElement);
    const next =
      at < 0
        ? (step > 0 ? 0 : items.length - 1)
        : (at + step + items.length) % items.length;
    items[next].focus();
  }

  setModels(models, selected) {
    this.renderMenu(models, selected);
    this.custom.value = "";
    this.choose(selected || MODEL_CUSTOM);
  }

  // A list fetched from the provider only adds entries: the model chosen, or
  // the name being typed, stays as it is.
  offer(models) {
    const refocus = this.menu.contains(document.activeElement);
    this.renderMenu(models, this.selected === MODEL_CUSTOM ? "" : this.selected);
    this.choose(this.selected);
    if (refocus) {
      (this.menu.querySelector('[aria-checked="true"]') ?? this.menu.firstElementChild)?.focus();
    }
  }

  renderMenu(models, selected) {
    const known = [...new Set([...models, selected].filter(Boolean))];
    const entries = [
      ...known.map((model) => [model, model]),
      [MODEL_CUSTOM, this.ctx.t("ModelSettings", "Type a model name")],
    ];
    setChildren(this.menu, entries.map(([model, label]) => this.menuItem(model, label)));
  }

  menuItem(model, label) {
    return el("button", {
      class: "model-menu-item",
      type: "button",
      role: "menuitemradio",
      "aria-checked": "false",
      tabindex: "-1",
      text: label,
      "data-model": model,
      onClick: () => {
        this.choose(model);
        this.setMenuOpen(false);
        if (model === MODEL_CUSTOM) this.custom.focus();
        else this.trigger.focus();
      },
    });
  }

  onKeydown(event) {
    // The typed name's own field keeps its arrow keys for the caret.
    if (event.target === this.custom && event.key !== "Escape") return;
    if (event.key === "Escape") {
      if (this.menu.hidden) return;
      event.preventDefault();
      event.stopPropagation();
      this.setMenuOpen(false);
      this.trigger.focus();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (this.menu.hidden) this.setMenuOpen(true);
      else this.moveFocus(event.key === "ArrowDown" ? 1 : -1);
    } else if (!this.menu.hidden && (event.key === "Home" || event.key === "End")) {
      event.preventDefault();
      const items = [...this.menu.children];
      (event.key === "Home" ? items[0] : items.at(-1))?.focus();
    }
  }
}

// One interface, saved or still being added: its identity in the head, its
// connection and request settings in the body, and one Save in the foot.
class InterfaceEditor {
  constructor(ctx, actions) {
    const { t } = ctx;
    this.ctx = ctx;
    this.actions = actions;
    this.providers = [];
    this.provider = null;
    this.item = null;
    this.loadToken = 0;
    this.baseline = "";
    // The keys the form revealed, the address they were stored for, and what
    // the box held there while the form points at another address.
    this.storedKeys = "";
    this.storedAddress = "";
    this.keysRevealed = false;
    this.awayFromStored = false;
    this.keysAtStored = "";
    this.choiceName = uniqueId("interface-provider");

    this.mark = el("span", { class: "interface-detail-mark-slot" });
    this.heading = el("h2", { class: "interface-detail-name", id: uniqueId("interface-detail-title") });
    this.subtitle = el("span", { class: "interface-detail-sub" });
    this.inUse = el("span", { class: "interface-in-use", text: t("ModelSettings", "In use") });
    this.useButton = el("button", {
      class: "btn btn-sm",
      type: "button",
      text: t("ModelSettings", "Use interface"),
      onClick: () => this.actions.use(this.item),
    });
    this.head = el("header", { class: "interface-detail-head" }, [
      this.mark,
      el("div", { class: "interface-detail-identity" }, [this.heading, this.subtitle]),
      this.inUse,
      this.useButton,
    ]);

    this.providerChoices = el("div", {
      class: "provider-choice-grid",
      role: "radiogroup",
      "aria-label": t("ModelSettings", "Providers"),
    });
    this.providerPanel = panel(t("ModelSettings", "Providers"), [this.providerChoices]);

    this.name = el("input", { type: "text", autocomplete: "off" });
    this.baseUrl = el("input", {
      type: "url",
      autocomplete: "off",
      spellcheck: "false",
      placeholder: "provider.example/v1",
    });
    this.apiKey = el("textarea", {
      rows: "3",
      autocomplete: "off",
      spellcheck: "false",
      class: "mono api-key-input",
      placeholder: t("ModelSettings", "One key per line, or separated by commas"),
    });
    this.keyCount = el("span", { class: "interface-key-count" });
    this.revealButton = el("button", {
      class: "btn btn-sm",
      type: "button",
      text: t("ModelSettings", "Edit keys"),
      onClick: () => this.revealKeys(),
    });
    this.clearKeysButton = el("button", {
      class: "btn btn-sm",
      type: "button",
      text: t("ModelSettings", "Clear keys"),
      onClick: () => this.clearKeys(),
    });
    this.keyStored = el("div", { class: "interface-key-stored" }, [
      this.keyCount,
      this.revealButton,
      this.clearKeysButton,
    ]);
    this.picker = new ModelPicker(
      ctx,
      async () => {
        const token = this.loadToken;
        await this.loadModels().catch(() => {});
        if (token === this.loadToken) this.picker.setMenuOpen(true);
      },
      () => this.updateDirty(),
    );
    this.modelStatus = el("span", { class: "interface-model-status", role: "status" });
    this.testButton = el("button", {
      class: "btn btn-sm",
      type: "button",
      text: t("ModelSettings", "Test interface"),
      onClick: () => this.test(),
    });
    const keysLabel = labelControl(
      el("label", { class: "settings-field-label", text: t("ModelSettings", "API keys") }),
      this.apiKey,
    );
    this.connectionPanel = panel(t("ModelSettings", "Connection"), [
      el("div", { class: "interface-field-grid" }, [
        field(t("ModelSettings", "Interface name"), this.name),
        field(t("ModelSettings", "Base URL"), this.baseUrl),
      ]),
      el("div", { class: "settings-field" }, [
        keysLabel,
        this.keyStored,
        this.apiKey,
        el("span", {
          class: "field-hint",
          text: t("ModelSettings", "Several keys run in parallel, each with its own quota."),
        }),
      ]),
      field(t("ModelSettings", "Model name"), this.picker.element),
      el("div", { class: "interface-model-row" }, [this.modelStatus, this.testButton]),
    ]);

    this.rpm = numberInput("0", "1");
    this.tpm = numberInput("0", "1");
    this.rpd = numberInput("0", "1");
    this.batchSize = numberInput("0", "1");
    this.maxRequestTokens = numberInput("0", "256");
    this.contextUnits = numberInput("0", "1");
    this.concurrency = numberInput("1", "1", "16");
    this.temperature = numberInput("0", "0.1", "2");
    this.temperature.placeholder = t("ModelSettings", "Provider default");
    this.thinking = el("select", {}, [
      el("option", { value: "", text: t("ModelSettings", "Provider default") }),
      ...THINKING_LEVELS.map((level) =>
        el("option", { value: level, text: t("ModelSettings", THINKING_LABELS[level]) }),
      ),
    ]);
    this.parameterInputs = {
      rpm: this.rpm,
      tpm: this.tpm,
      rpd: this.rpd,
      batch_size: this.batchSize,
      max_request_tokens: this.maxRequestTokens,
      context_units: this.contextUnits,
      concurrency: this.concurrency,
      temperature: this.temperature,
      thinking_level: this.thinking,
    };
    this.ratePanel = panel(t("ModelSettings", "Rate limits"), [
      el("div", { class: "interface-field-grid interface-field-grid-3" }, [
        field(t("ModelSettings", "Requests per minute (RPM)"), this.rpm),
        field(t("ModelSettings", "Input tokens per minute (TPM)"), this.tpm),
        field(t("ModelSettings", "Requests per day (RPD)"), this.rpd),
      ]),
      el("span", { class: "field-hint", text: t("ModelSettings", "0 means unlimited.") }),
    ]);
    this.batchPanel = panel(t("ModelSettings", "Batching"), [
      el("div", { class: "interface-field-grid" }, [
        field(
          t("ModelSettings", "Tokens per request"),
          this.maxRequestTokens,
          t("ModelSettings", "A sentence stays whole; 0 sets no budget."),
        ),
        field(
          t("ModelSettings", "Maximum sentences per request"),
          this.batchSize,
          t("ModelSettings", "0 leaves the token budget in charge."),
        ),
        field(t("ModelSettings", "Preceding lines as context"), this.contextUnits),
        field(
          t("ModelSettings", "Concurrent requests per key"),
          this.concurrency,
          t("ModelSettings", "Multiplied by the number of keys; RPM and TPM still apply."),
        ),
      ]),
      el("span", {
        class: "field-hint",
        text: t("ModelSettings", "Token counts are estimates for providers with their own tokenizer."),
      }),
    ]);
    this.generationPanel = panel(t("ModelSettings", "Generation"), [
      el("div", { class: "interface-field-grid" }, [
        field(t("ModelSettings", "Temperature"), this.temperature),
        field(t("ModelSettings", "Thinking level"), this.thinking),
      ]),
    ]);

    this.deleteButton = el("button", {
      class: "btn interface-delete",
      type: "button",
      text: t("ModelSettings", "Delete interface"),
      onClick: () => this.actions.remove(this.item),
    });
    this.status = el("span", { class: "interface-save-status", role: "status" });
    this.cancelButton = el("button", {
      class: "btn",
      type: "button",
      text: t("Common", "Cancel"),
      // A new interface goes back to choosing its provider, and the foot with
      // it, so focus moves to that choice instead.
      onClick: () => {
        this.reload();
        const target = this.foot.hidden ? this.providerChoices.querySelector("input") : this.saveButton;
        target?.focus();
      },
    });
    this.saveButton = el("button", {
      class: "btn btn-primary",
      type: "button",
      text: t("Common", "Save"),
      onClick: () => this.save(),
    });

    this.settings = el("div", { class: "interface-detail-columns" }, [
      el("div", { class: "interface-detail-stack" }, [this.connectionPanel, this.generationPanel]),
      el("div", { class: "interface-detail-stack" }, [this.ratePanel, this.batchPanel]),
    ]);
    this.body = el("div", { class: "interface-detail-body" }, [
      el("div", { class: "interface-detail-column" }, [this.providerPanel, this.settings]),
    ]);
    this.foot = el("footer", { class: "interface-detail-foot" }, [
      this.deleteButton,
      this.status,
      this.cancelButton,
      this.saveButton,
    ]);
    this.element = el("section", {
      class: "interface-detail",
      "aria-labelledby": this.heading.id,
    }, [this.head, this.body, this.foot]);

    this.lookUpModels = createApiKeyModelLookup((key) => {
      this.loadModels(key).catch(() => {});
    });
    this.body.addEventListener("input", () => this.updateDirty());
    this.body.addEventListener("change", () => this.updateDirty());
    this.baseUrl.addEventListener("input", () => this.followAddress());
    this.apiKey.addEventListener("input", () => this.lookUpModels(this.apiKey.value));
  }

  load(providers, provider, item, active) {
    if ((item?.id ?? null) !== (this.item?.id ?? null)) this.body.scrollTop = 0;
    this.lookUpModels("");
    this.loadToken += 1;
    this.picker.fetchButton.disabled = false;
    this.providers = providers;
    this.provider = provider;
    this.item = item;
    this.name.value = item?.name ?? "";
    this.baseUrl.value = item?.base_url ?? provider?.base_url ?? "";
    const fields = parameterFields(item);
    for (const [key, input] of Object.entries(this.parameterInputs)) input.value = fields[key];
    this.picker.setMenuOpen(false);
    this.picker.setModels([], item?.model ?? "");
    this.setModelStatus(this.connectionPrompt(Boolean(item?.credential_count)), false);
    this.setStatus("", false);
    this.renderProviderChoices();
    this.renderHead(active);
    this.resetKeys();
    this.showSettings();
    this.deleteButton.hidden = item === null;
    this.baseline = this.snapshot();
    this.updateDirty();
  }

  reload() {
    this.load(this.providers, this.provider && this.item ? this.provider : null, this.item, this.active);
  }

  renderHead(active) {
    const { t } = this.ctx;
    this.active = active;
    const item = this.item;
    setChildren(
      this.mark,
      item ? providerMark(item.provider, this.provider.label, "interface-detail-mark") : null,
    );
    this.mark.hidden = item === null;
    this.heading.textContent = item ? item.name : t("ModelSettings", "Add interface");
    this.subtitle.textContent = item
      ? `${this.provider.label} / ${item.model}`
      : (this.provider?.label ?? "");
    this.subtitle.hidden = !this.subtitle.textContent;
    this.inUse.hidden = !item || !active;
    this.useButton.hidden = !item || active;
  }

  setActive(active) {
    this.renderHead(active);
  }

  renderProviderChoices() {
    this.providerPanel.hidden = this.item !== null;
    if (this.item !== null) return;
    setChildren(this.providerChoices, this.providers.map((provider) => {
      const input = el("input", {
        type: "radio",
        class: "visually-hidden",
        name: this.choiceName,
        value: provider.key,
        checked: this.provider?.key === provider.key,
      });
      input.addEventListener("change", () => this.chooseProvider(provider));
      const host = addressHost(provider.base_url);
      return el("label", { class: "provider-choice" }, [
        input,
        providerMark(provider.key, provider.label, "provider-monogram"),
        el("span", { class: "provider-choice-text" }, [
          el("span", { class: "provider-choice-label", text: provider.label }),
          host
            ? el("span", { class: "provider-choice-host", text: host, title: host })
            : el("span", {
              class: "provider-choice-host is-custom",
              text: this.ctx.t("ModelSettings", "Custom address"),
            }),
        ]),
      ]);
    }));
  }

  // A new interface takes its name and address from the provider it is for,
  // until the user writes their own. Models belong to one provider, so the
  // choice of model starts over; a typed key is sent to the new provider only
  // when the user asks for its models.
  chooseProvider(provider) {
    const previous = this.provider;
    if (!this.name.value.trim() || this.name.value === previous?.label) {
      this.name.value = provider.label;
    }
    if (!this.baseUrl.value.trim() || this.baseUrl.value === (previous?.base_url ?? "")) {
      this.baseUrl.value = provider.base_url ?? "";
    }
    this.lookUpModels("");
    this.loadToken += 1;
    this.picker.fetchButton.disabled = false;
    this.provider = provider;
    this.storedAddress = this.baseUrl.value;
    this.picker.setMenuOpen(false);
    this.picker.setModels([], "");
    this.setModelStatus(this.connectionPrompt(Boolean(this.firstKey())), false);
    this.renderHead(false);
    this.showSettings();
    this.updateDirty();
  }

  // The Local provider lists its models without a key.
  connectionPrompt(hasKey) {
    const { t } = this.ctx;
    if (!this.provider) return "";
    if (this.provider.key === "local") {
      return this.baseUrl.value.trim() ? "" : t("ModelSettings", "Enter a Base URL to fetch models.");
    }
    return hasKey ? "" : t("ModelSettings", "Enter a key to fetch models.");
  }

  // Until a new interface has a provider, its settings show what comes next
  // but take no input.
  showSettings() {
    this.settings.inert = this.provider === null;
    this.foot.hidden = this.provider === null;
  }

  // The key box starts empty; the interface's stored keys stay behind their
  // count until the user asks to edit them.
  resetKeys() {
    this.apiKey.value = "";
    this.storedKeys = "";
    this.storedAddress = this.item?.base_url ?? this.provider?.base_url ?? "";
    this.keysRevealed = false;
    this.awayFromStored = false;
    this.keysAtStored = "";
    this.renderKeys();
  }

  renderKeys() {
    const { t } = this.ctx;
    const count = this.item?.credential_count ?? 0;
    const stored = count > 0 && !this.awayFromStored;
    this.keyStored.hidden = !stored;
    this.keyCount.textContent = t("ModelSettings", "{count} API keys stored", { count });
    this.revealButton.hidden = this.keysRevealed;
    this.apiKey.hidden = stored && !this.keysRevealed;
  }

  keysVisible() {
    return !this.apiKey.hidden;
  }

  firstKey() {
    return this.keysVisible() ? firstApiKey(this.apiKey.value) : "";
  }

  // Revealed stored keys are what the interface already has; only keys the
  // user typed or removed count as a change.
  snapshot() {
    const fields = {};
    // A number field holding text it cannot read reports it as blank, so it
    // is told apart from a field that is really empty.
    for (const [key, input] of Object.entries(this.parameterInputs)) {
      fields[key] = input.validity.badInput ? "<unreadable>" : input.value;
    }
    return JSON.stringify({
      provider: this.provider?.key ?? null,
      name: this.name.value,
      baseUrl: this.baseUrl.value,
      model: this.picker.current(),
      keys: !this.keysVisible() || this.apiKey.value === this.storedKeys ? null : this.apiKey.value,
      fields,
    });
  }

  isDirty() {
    return this.snapshot() !== this.baseline;
  }

  updateDirty() {
    const { t } = this.ctx;
    const dirty = this.isDirty();
    this.cancelButton.hidden = !dirty;
    this.testButton.disabled = this.item === null || dirty;
    this.testButton.title = this.testButton.disabled
      ? t("ModelSettings", "Save changes before testing.")
      : "";
    if (dirty) this.setStatus("", false);
  }

  setStatus(text, failed) {
    this.status.textContent = text;
    this.status.classList.toggle("severity-error", failed);
  }

  setModelStatus(text, failed) {
    this.modelStatus.textContent = text;
    this.modelStatus.classList.toggle("severity-error", failed);
  }

  // Stored keys belong to the address they were saved for: while the form
  // points at another address they leave the box, and a key typed there is
  // for that address only.
  followAddress() {
    const { t } = this.ctx;
    const localPrompt = this.provider?.key === "local" ? this.connectionPrompt(false) : null;
    if (localPrompt !== null) this.setModelStatus(localPrompt, false);
    if (!this.item?.credential_count) return;
    const address = this.baseUrl.value.trim() || this.provider.base_url;
    const away = !sameAddress(this.storedAddress, address);
    if (away === this.awayFromStored) return;
    this.awayFromStored = away;
    if (away) {
      this.keysAtStored = this.apiKey.value;
      this.apiKey.value = "";
      if (localPrompt === null) {
        this.setModelStatus(
          t("ModelSettings", "Stored keys stay with their own address. Enter a key for this one."),
          false,
        );
      }
    } else {
      const typed = this.apiKey.value.trim() !== "";
      this.apiKey.value = this.keysAtStored;
      if (typed || localPrompt === null) {
        this.setModelStatus(
          localPrompt || (typed ? t("ModelSettings", "The key typed for the other address was removed.") : ""),
          false,
        );
      }
    }
    this.renderKeys();
    this.updateDirty();
  }

  async revealKeys() {
    const token = this.loadToken;
    try {
      const keys = await storedApiKeysText(this.ctx.bridge, this.item);
      if (token !== this.loadToken) return;
      this.storedKeys = keys;
      this.keysRevealed = true;
      // The keys belong to the stored address, which the form may have left
      // while they were read.
      if (this.awayFromStored) {
        this.keysAtStored = keys;
        this.renderKeys();
        return;
      }
      this.apiKey.value = keys;
      this.renderKeys();
      this.updateDirty();
      this.apiKey.focus();
      this.loadModels().catch(() => {});
    } catch (error) {
      if (token === this.loadToken) this.setModelStatus(error.message, true);
    }
  }

  // Keys are stored per provider and address, so every interface at this
  // address loses them together.
  async clearKeys() {
    const { t } = this.ctx;
    const confirmed = await confirmDialog(this.ctx, {
      message: t(
        "ModelSettings",
        "Clear the API keys stored for {address}? Every interface at this address loses them.",
        { address: this.storedAddress || this.provider.label },
      ),
      confirmText: t("ModelSettings", "Clear keys"),
    });
    if (!confirmed) return;
    // A key lookup started before the clear no longer belongs to this form.
    this.loadToken += 1;
    this.picker.fetchButton.disabled = false;
    const token = this.loadToken;
    try {
      const result = await this.ctx.bridge.clear_provider_interface_keys(this.item.id);
      if (token !== this.loadToken) return;
      this.item = result.interface;
      this.storedKeys = "";
      if (this.keysRevealed) this.apiKey.value = "";
      this.keysRevealed = false;
      this.renderKeys();
      this.apiKey.focus();
      this.updateDirty();
      await this.actions.changed();
    } catch (error) {
      if (token === this.loadToken) this.setModelStatus(error.message, true);
    }
  }

  // A reply that arrives after another interface was opened, or after another
  // key or address was typed, is not this form's any more.
  stale(token, expectedKey, address) {
    return token !== this.loadToken
      || !sameAddress(address, this.baseUrl.value)
      || (expectedKey && expectedKey !== this.firstKey());
  }

  async loadModels(expectedKey = null) {
    if (this.provider === null) return;
    // A typed key goes only to the address on screen while it is still typed.
    if (expectedKey && expectedKey !== this.firstKey()) return;
    const token = this.loadToken;
    const address = this.baseUrl.value.trim();
    this.picker.fetchButton.disabled = true;
    try {
      // Whatever is on screen, never what was last saved: a key typed into the
      // form is used before it is stored, and a blank key falls back to the
      // one already held for the interface being edited.
      const result = await this.ctx.bridge.discover_provider_models(
        this.provider.key,
        address || null,
        expectedKey || this.firstKey() || null,
        "",
        this.item?.id ?? null,
      );
      if (this.stale(token, expectedKey, address)) return;
      this.picker.offer(result.models);
      this.setModelStatus(
        this.ctx.t("ModelSettings", "{count} models available.", { count: result.models.length }),
        false,
      );
    } catch (error) {
      if (this.stale(token, expectedKey, address)) return;
      this.setModelStatus(error.message, true);
      throw error;
    } finally {
      if (token === this.loadToken) this.picker.fetchButton.disabled = false;
    }
  }

  async test() {
    const { t } = this.ctx;
    const token = this.loadToken;
    this.testButton.disabled = true;
    this.setModelStatus(t("ModelSettings", "Testing..."), false);
    try {
      const result = await this.ctx.bridge.test_provider_interface(this.item.id);
      if (token !== this.loadToken) return;
      this.setModelStatus(
        t("ModelSettings", "Connection ready; {count} models found.", { count: result.models }),
        false,
      );
    } catch (error) {
      if (token === this.loadToken) this.setModelStatus(error.message, true);
    } finally {
      if (token === this.loadToken) this.updateDirty();
    }
  }

  async save() {
    const { t } = this.ctx;
    if (this.provider === null) return;
    const model = this.picker.current();
    if (!this.name.value.trim()) {
      this.setStatus(t("ModelSettings", "Enter an interface name."), true);
      this.name.focus();
      return;
    }
    if (!model) {
      this.setStatus(t("ModelSettings", "Choose or type a model name."), true);
      return;
    }
    // A number field holding text it cannot read reports it as blank, which
    // would otherwise be saved as 0 or as the provider's default.
    const unreadable = Object.values(this.parameterInputs).find((input) => input.validity.badInput);
    if (unreadable) {
      this.setStatus(t("ModelSettings", "Enter a number."), true);
      unreadable.focus();
      return;
    }
    const fields = {};
    for (const [key, input] of Object.entries(this.parameterInputs)) fields[key] = input.value;
    const problem = parameterProblem(fields);
    if (problem) {
      const message = !problem.whole
        ? "Enter a number from {min} to {max}."
        : problem.max === null
          ? "Enter a whole number of {min} or more."
          : "Enter a whole number from {min} to {max}.";
      this.setStatus(t("ModelSettings", message, { min: problem.min, max: problem.max }), true);
      this.parameterInputs[problem.key].focus();
      return;
    }
    const typed = this.keysVisible() && this.apiKey.value !== this.storedKeys;
    // A revealed list is every key stored for its address, so the keys taken
    // out of it are no longer stored.
    const replaceKeys = typed && this.keysRevealed && !this.awayFromStored;
    const keys = replaceKeys || (typed && this.apiKey.value.trim()) ? this.apiKey.value : null;
    // A new interface has no id yet, so its form is gone once any other form
    // loads; a stored interface stays on show while its form holds it.
    let shownId = this.item?.id ?? null;
    const token = this.loadToken;
    const stillShown = () =>
      shownId === null ? token === this.loadToken : (this.item?.id ?? null) === shownId;
    // Nothing in the form changes while it is being saved, Cancel and Delete
    // included.
    const locked = [this.saveButton, this.cancelButton, this.deleteButton];
    for (const control of locked) control.disabled = true;
    this.saveButton.setAttribute("aria-busy", "true");
    this.body.inert = true;
    this.setStatus("", false);
    try {
      const result = await this.ctx.bridge.save_provider_interface(
        {
          id: this.item?.id ?? null,
          name: this.name.value.trim(),
          provider: this.provider.key,
          model,
          base_url: this.baseUrl.value.trim() || null,
          api_key_env: "",
          ...parameterValues(fields),
        },
        keys,
        replaceKeys,
      );
      // Another interface opened while this one saved: the list learns of the
      // save, and the form on show stays as it is.
      if (!stillShown()) {
        await this.actions.changed();
        return;
      }
      this.item = result.interface;
      shownId = result.interface.id;
      this.resetKeys();
      this.renderHead(this.active);
      this.renderProviderChoices();
      this.deleteButton.hidden = false;
      this.baseline = this.snapshot();
      this.updateDirty();
      await this.actions.saved(result.interface.id);
      this.setStatus(t("ModelSettings", "Saved"), false);
    } catch (error) {
      if (stillShown()) this.setStatus(error.message, true);
      else this.ctx.showError(error);
    } finally {
      this.body.inert = false;
      for (const control of locked) control.disabled = false;
      this.saveButton.removeAttribute("aria-busy");
    }
  }
}

class ModelSettingsScreen {
  constructor(ctx) {
    const { t } = ctx;
    this.ctx = ctx;
    this.catalog = { providers: [], interfaces: [], active_interface_id: null };
    this.refreshes = 0;
    this.shownRefresh = 0;
    this.selectionGeneration = 0;
    this.selectedId = null;
    this.list = el("div", { class: "interface-list" });
    this.addButton = el("button", {
      class: "btn btn-sm interface-add",
      type: "button",
      text: t("ModelSettings", "Add interface"),
      onClick: () => this.select(NEW_INTERFACE),
    });
    this.editor = new InterfaceEditor(ctx, {
      use: (item) => this.use(item),
      remove: (item) => this.remove(item),
      saved: (id) => {
        this.selectedId = id;
        return this.refresh({ reload: true });
      },
      changed: () => this.refresh(),
    });
    this.element = el("div", { class: "model-screen" }, [
      el("div", { class: "model-body" }, [
        el("nav", { class: "model-rail", "aria-label": t("ModelSettings", "Interfaces") }, [
          el("div", { class: "model-rail-head" }, [
            el("span", { class: "model-rail-title", text: t("ModelSettings", "Interfaces") }),
            this.addButton,
          ]),
          this.list,
        ]),
        el("div", { class: "model-main" }, [this.editor.element]),
      ]),
    ]);
  }

  ordered() {
    return orderedInterfaces(this.catalog.providers, this.catalog.interfaces);
  }

  interfaceFor(id) {
    return this.catalog.interfaces.find((item) => item.id === id) ?? null;
  }

  isActive(item) {
    return item !== null && item.id === this.catalog.active_interface_id;
  }

  async refresh({ reload = false } = {}) {
    const asked = ++this.refreshes;
    const selectionGeneration = this.selectionGeneration;
    const catalog = await this.ctx.bridge.provider_interfaces();
    // A list read before the one on show is older than it.
    if (asked < this.shownRefresh) return;
    this.shownRefresh = asked;
    // Brand names read the same in every language; only descriptive provider
    // names have a translation.
    catalog.providers = catalog.providers.map((provider) => ({
      ...provider,
      label: this.ctx.t("ModelSettings", provider.label),
    }));
    this.catalog = catalog;
    const kept = this.selectedId === NEW_INTERFACE || this.interfaceFor(this.selectedId) !== null;
    if (!kept) {
      this.selectedId =
        this.interfaceFor(this.catalog.active_interface_id)?.id ??
        this.ordered()[0]?.id ??
        NEW_INTERFACE;
    }
    this.renderList();
    // Typed changes outlive a refresh from elsewhere; they go only when the
    // interface they belong to is gone or the user saved or discarded them.
    // A selection made while the reload was pending may have a new draft.
    const forced = reload && this.selectionGeneration === selectionGeneration;
    if (forced || !kept || !this.editor.isDirty()) this.loadEditor();
    else this.editor.setActive(this.isActive(this.interfaceFor(this.selectedId)));
  }

  loadEditor() {
    const item = this.selectedId === NEW_INTERFACE ? null : this.interfaceFor(this.selectedId);
    const provider = item ? presetFor(this.catalog.providers, item.provider) : null;
    this.editor.load(this.catalog.providers, provider, item, this.isActive(item));
  }

  renderList() {
    const { t } = this.ctx;
    const focusedId = this.list.contains(document.activeElement) ? document.activeElement.dataset.id : null;
    const rows = this.ordered().map((item) => this.row(item));
    setChildren(
      this.list,
      rows.length
        ? rows
        : el("p", { class: "interface-list-empty", text: t("ModelSettings", "No configured interfaces") }),
    );
    rows.find((row) => row.dataset.id === focusedId)?.focus();
    this.addButton.setAttribute("aria-pressed", String(this.selectedId === NEW_INTERFACE));
  }

  row(item) {
    const { t } = this.ctx;
    const provider = presetFor(this.catalog.providers, item.provider);
    return el("button", {
      class: "interface-row",
      type: "button",
      "data-id": item.id,
      "aria-current": item.id === this.selectedId ? "true" : null,
      onClick: () => this.select(item.id),
    }, [
      providerMark(item.provider, provider.label, "provider-monogram"),
      el("span", { class: "interface-row-text" }, [
        el("span", { class: "interface-row-name", text: item.name }),
        el("span", { class: "interface-row-model", text: item.model }),
      ]),
      this.isActive(item)
        ? el("span", { class: "interface-in-use", text: t("ModelSettings", "In use") })
        : null,
    ]);
  }

  async confirmDiscard(message = this.ctx.t("ModelSettings", "Discard unsaved changes?")) {
    if (!this.editor.isDirty()) return true;
    return Boolean(await confirmDialog(this.ctx, {
      message,
      confirmText: this.ctx.t("ModelSettings", "Discard"),
    }));
  }

  async select(id) {
    if (id === this.selectedId) return;
    if (!(await this.confirmDiscard())) return;
    this.selectionGeneration += 1;
    this.selectedId = id;
    this.renderList();
    this.loadEditor();
  }

  // The Use button hides once its interface is in use, so the focus it held
  // moves to the interface's row.
  async use(item) {
    const hadFocus = document.activeElement === this.editor.useButton;
    try {
      await this.ctx.bridge.activate_provider_interface(item.id);
      await this.refresh();
      if (hadFocus) this.focusCurrent();
    } catch (error) {
      this.editor.setStatus(error.message, true);
    }
  }

  focusCurrent() {
    (this.list.querySelector('[aria-current="true"]') ?? this.addButton).focus();
  }

  async remove(item) {
    const { t } = this.ctx;
    const confirmed = await confirmDialog(this.ctx, {
      message: t("ModelSettings", "Delete interface {name}?", { name: item.name }),
      confirmText: t("ModelSettings", "Delete"),
    });
    if (!confirmed) return;
    try {
      const result = await this.ctx.bridge.delete_provider_interface(item.id);
      // The user may have opened another interface while the deletion ran;
      // its form and focus stay as they are.
      const wasShown = this.selectedId === item.id;
      if (wasShown) this.selectedId = result.active_interface_id;
      await this.refresh({ reload: wasShown });
      if (wasShown) this.focusCurrent();
    } catch (error) {
      this.editor.setStatus(error.message, true);
    }
  }
}
