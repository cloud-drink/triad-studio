const ModelMenu = (() => {
  const effortNames = { low: "低", medium: "中", high: "高", xhigh: "很高", max: "最高", ultra: "超高" };
  const effortOrder = Object.keys(effortNames);
  const catalogs = new Map();
  const levelName = (level) => level == null ? "默认" : (effortNames[level] || level);
  const same = (a, b) => a.model === b.model && a.effort === b.effort;

  function buildCatalog(agent, models) {
    const choices = [];
    const families = new Map();
    for (const model of models) {
      // ACP 的部分模型把档位编码在 ID 和名称中，两个字段都匹配才合并为模型族。
      const suffix = agent === "antigravity" && !model.efforts?.length &&
        model.id.match(/^(.+)-(low|medium|high|xhigh|max|ultra)$/);
      const ending = suffix && model.name?.match(/\s*\((low|medium|high|xhigh|max|ultra)\)$/i);
      if (ending && ending[1].toLowerCase() === suffix[2]) {
        const name = model.name.slice(0, ending.index).trim();
        const key = suffix[1] + ":" + name;
        if (!families.has(key)) {
          const family = { name, variants: [] };
          families.set(key, family);
          choices.push(family);
        }
        families.get(key).variants.push({ model, level: suffix[2] });
      } else {
        choices.push({ model });
      }
    }
    return choices.map(({ model, name, variants }) => {
      if (variants?.length > 1) {
        const levels = variants.sort((a, b) => effortOrder.indexOf(a.level) - effortOrder.indexOf(b.level))
          .map(({ model: variant, level }) => ({ model: variant.id, effort: null, level }));
        return { name, levels, encoded: true, initial: levels.find((level) => level.level === "medium") || levels[0] };
      }
      const entry = model || variants[0].model;
      const initial = { model: entry.id, effort: null, level: null };
      return {
        name: entry.name || entry.id,
        initial,
        levels: [initial, ...Array.from(new Set(entry.efforts || []), (level) => ({ model: entry.id, effort: level, level }))],
      };
    });
  }

  function findChoice(choices, state) {
    return choices.find((choice) => choice.levels.some((level) => level.model === state.model));
  }

  function levelIndex(choice, state) {
    return choice.levels.findIndex((level) => choice.encoded ? level.model === state.model : same(level, state));
  }

  function describe(agent, state) {
    const choice = findChoice(catalogs.get(agent) || [], state);
    const selected = choice?.levels[levelIndex(choice, state)];
    const level = selected?.level ?? state.effort;
    return { name: choice?.name || state.model || "默认模型", effort: level == null ? "" : levelName(level) };
  }

  function renderSlider(choice, state, onCommit) {
    const footer = el("div", "model-effort");
    const header = el("div", "model-effort-header");
    const label = el("label", "", "推理等级"), value = el("output", "model-effort-value");
    const rail = el("div", "model-effort-rail");
    const fill = el("div", "model-effort-fill");
    const scale = el("div", "model-effort-scale");
    const ticks = el("span", "model-effort-ticks");
    const thumb = el("span", "model-effort-thumb");
    fill.setAttribute("aria-hidden", "true");
    scale.setAttribute("aria-hidden", "true");
    const slider = el("input", "model-effort-input");
    const last = choice.levels.length - 1;
    slider.id = "model-effort";
    slider.type = "range";
    slider.min = "0";
    slider.max = String(last);
    slider.step = "1";
    label.htmlFor = slider.id;
    value.htmlFor = slider.id;
    header.append(label, value);
    choice.levels.forEach(() => ticks.appendChild(el("i")));
    scale.append(ticks, thumb);
    rail.append(fill, scale, slider);
    footer.append(header, rail);

    let drag = null;

    function paint(position) {
      const level = levelName(choice.levels[Math.round(position)].level);
      if (value.textContent !== level) value.textContent = level;
      if (!drag) slider.setAttribute("aria-valuetext", level);
      rail.style.setProperty("--effort-position", (100 * position / last) + "%");
      rail.classList.toggle("has-effort", position > 0);
    }

    function sync(current) {
      slider.value = String(Math.max(0, levelIndex(choice, current)));
      if (!drag) paint(Number(slider.value));
    }
    slider.addEventListener("input", () => {
      if (!drag) paint(Number(slider.value));
    });
    slider.addEventListener("change", () => onCommit(choice.levels[Number(slider.value)]));

    function pointerPosition(event) {
      const { left, width } = scale.getBoundingClientRect();
      if (!width) return Number(slider.value);
      return last * Math.min(1, Math.max(0, (event.clientX - left - drag.offset) / width));
    }

    rail.addEventListener("pointerdown", (event) => {
      if (!event.isPrimary || event.button !== 0 || slider.disabled) return;
      // 指针连续移动，键盘和辅助技术仍使用原生的离散档位。
      event.preventDefault();
      slider.focus({ preventScroll: true });
      const knob = thumb.getBoundingClientRect();
      const delta = event.clientX - (knob.left + knob.width / 2);
      drag = { id: event.pointerId, offset: Math.abs(delta) <= knob.width / 2 ? delta : 0 };
      rail.setPointerCapture(event.pointerId);
      rail.classList.add("is-dragging");
      paint(pointerPosition(event));
    });
    rail.addEventListener("pointermove", (event) => {
      if (drag?.id === event.pointerId) paint(pointerPosition(event));
    });
    rail.addEventListener("pointerup", (event) => {
      if (drag?.id !== event.pointerId) return;
      const next = Math.round(pointerPosition(event));
      const previous = Number(slider.value);
      drag = null;
      rail.classList.remove("is-dragging");
      if (!slider.disabled) slider.value = String(next);
      paint(Number(slider.value));
      if (Number(slider.value) !== previous) slider.dispatchEvent(new Event("change", { bubbles: true }));
    });
    function cancelDrag(event) {
      if (drag?.id !== event.pointerId) return;
      drag = null;
      rail.classList.remove("is-dragging");
      paint(Number(slider.value));
    }
    rail.addEventListener("pointercancel", cancelDrag);
    rail.addEventListener("lostpointercapture", cancelDrag);
    sync(state);
    return { footer, slider, sync };
  }

  function open(anchor, initialAgent, { switchAgent, load, read, save, onCatalog }) {
    const dd = Dropdown.open(anchor, "model-menu", { preferAbove: Boolean(switchAgent) });
    if (!dd) return;
    dd.root.setAttribute("aria-label", "讨论室模型设置");
    const top = el("div", "model-menu-top");
    const body = el("div", "model-menu-body");
    const pending = new Map();
    let agent, revision = 0;
    dd.body.append(top, body);

    if (switchAgent) {
      const providers = el("div", "model-providers");
      providers.setAttribute("role", "group");
      providers.setAttribute("aria-label", "选择 AI");
      for (const id of AGENT_IDS) {
        const button = el("button", "model-provider");
        button.type = "button";
        button.dataset.agent = id;
        button.append(agentAvatar(id), el("span", "", NAMES[id]));
        button.onclick = () => { switchAgent(id); select(id); };
        providers.appendChild(button);
      }
      top.appendChild(providers);
    }

    async function select(id) {
      agent = id;
      const rev = ++revision;
      top.querySelectorAll(".model-provider").forEach((button) =>
        button.setAttribute("aria-pressed", String(button.dataset.agent === id)));
      body.replaceChildren(el("div", "dropdown-note", "正在读取模型…"));
      dd.reposition();
      try {
        if (!pending.has(id)) pending.set(id, load(id));
        const res = await pending.get(id);
        if (dd.closed || revision !== rev) return;
        const choices = buildCatalog(id, res.models);
        catalogs.set(id, choices);
        onCatalog(id);
        draw(id, res, choices, rev);
      } catch (err) {
        pending.delete(id);
        if (dd.closed || revision !== rev) return;
        body.replaceChildren(el("div", "dropdown-note error", "加载失败：" + err.message));
        dd.reposition();
      }
    }

    function draw(id, res, choices, rev, refocus = false) {
      const state = read(id);
      const selected = findChoice(choices, state);
      const scroll = body.querySelector(".dropdown-options")?.scrollTop;
      const label = el("div", "model-list-heading", switchAgent ? "模型" : NAMES[id] + " 模型");
      if (res.cached) label.appendChild(el("span", "dropdown-cache", "缓存"));
      const list = el("div", "dropdown-options model-options");
      const error = el("div", "dropdown-note error", res.error || "");
      error.setAttribute("role", "status");
      const alive = () => !dd.closed && revision === rev && agent === id;
      let switching = false, write = 0, range;
      const selectedLevel = el("span", "model-row-effort", describe(id, state).effort);

      async function selectModel(selection) {
        if (switching || same(selection, read(id))) return;
        switching = true;
        if (range) range.slider.disabled = true;
        try {
          await save(id, selection);
          if (alive()) draw(id, res, choices, rev, true);
        } catch (err) {
          if (alive()) error.textContent = "保存失败：" + err.message;
        } finally {
          switching = false;
          if (range) range.slider.disabled = false;
        }
      }

      list.appendChild(Dropdown.item("默认模型", () => selectModel({ model: null, effort: null }), {
        leading: icon("spark"), selected: !state.model,
      }));
      for (const choice of choices) {
        const row = Dropdown.item(choice.name, () => {
          if (choice !== selected) selectModel(choice.initial);
        }, { leading: icon("spark"), selected: choice === selected });
        if (choice === selected) row.querySelector(".dropdown-copy").appendChild(selectedLevel);
        list.appendChild(row);
      }
      if (!choices.length) list.appendChild(el("p", "dropdown-note", "没有可选模型"));
      body.replaceChildren(label, list, error);
      if (selected && selected.levels.length > 1) {
        range = renderSlider(selected, state, async (selection) => {
          const requested = ++write;
          try {
            await save(id, selection);
            if (!alive() || requested !== write || !range.slider.isConnected) return;
            error.textContent = "";
          } catch (err) {
            if (!alive() || requested !== write || !range.slider.isConnected) return;
            error.textContent = "保存失败：" + err.message;
          }
          const current = read(id);
          selectedLevel.textContent = describe(id, current).effort;
          // 拖动下一档但尚未松手时，保留滑杆当前位置。
          if (Number(range.slider.value) === selected.levels.indexOf(selection)) range.sync(current);
        });
        body.appendChild(range.footer);
      }
      dd.reposition();
      if (scroll !== undefined) list.scrollTop = scroll;
      const active = list.querySelector(".selected");
      if (active && scroll === undefined && active.getBoundingClientRect().bottom > list.getBoundingClientRect().bottom) {
        list.scrollTop += active.getBoundingClientRect().top - list.getBoundingClientRect().top;
      }
      if (refocus) active?.focus({ preventScroll: true });
    }

    select(initialAgent);
  }

  return { open, describe, reset: () => catalogs.clear() };
})();
