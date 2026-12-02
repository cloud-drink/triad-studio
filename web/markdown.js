// 本地 Markdown 解析器。消息内容不执行 HTML，外部图片按需加载。
const webUrl = /^https?:\/\//i;
const webLink = /^(https?:\/\/|mailto:)/i;
const imagePath = /\.(?:png|jpe?g|gif|webp|avif|bmp|svg)$/i;
const rasterData = /^data:image\/(?:png|jpeg|gif|webp|avif|bmp);base64,[A-Za-z0-9+/]+={0,2}$/i;

function imageSource(src) {
  if (webUrl.test(src) || (src.length <= 1500000 && rasterData.test(src))) return src;
  const local = src.replace(/^sandbox:(?=\/)/, "");
  if (/^(?:[a-z][a-z\d+.-]*:|[/\\]{2})/i.test(local)) return "";
  try {
    const path = decodeURIComponent(local);
    if (!imagePath.test(path) || /[\x00-\x1f\\]/.test(path)) return "";
    return "/api/workspace/image?" + new URLSearchParams({ workspace: workspace || "", path });
  } catch { return ""; }
}

const markdownParser = window.markdownit?.({ html: false, breaks: true, linkify: true });
if (markdownParser) {
  const safeLink = markdownParser.validateLink.bind(markdownParser);
  markdownParser.validateLink = (url) => (webLink.test(url) && safeLink(url)) || Boolean(imageSource(url));
  markdownParser.renderer.rules.link_open = (tokens, index, options, _env, renderer) => {
    const token = tokens[index];
    const href = token.attrGet("href") || "";
    if (webLink.test(href)) {
      token.attrSet("target", "_blank");
      token.attrSet("rel", "noopener noreferrer");
    } else if (href) {
      token.attrs.splice(token.attrIndex("href"), 1);
    }
    return renderer.renderToken(tokens, index, options);
  };
  markdownParser.renderer.rules.image = (tokens, index, options, env, renderer) => {
    const alt = renderer.renderInlineAsText(tokens[index].children || [], options, env);
    const escape = markdownParser.utils.escapeHtml;
    const src = tokens[index].attrGet("src") || "";
    return `<span class="markdown-image" data-source="${escape(src)}">${escape(alt || "图片")}</span>`;
  };
}

function showMarkdownImage(frame) {
  const href = imageSource(frame.dataset.source);
  const label = frame.textContent;
  if (!href) return;
  const load = () => {
    const image = el("img");
    image.alt = label;
    image.loading = "lazy";
    image.decoding = "async";
    image.referrerPolicy = "no-referrer";
    image.addEventListener("error", () => {
      frame.dataset.failed = "true";
      frame.replaceChildren(el("span", "", `图片无法加载 · ${label}`));
    }, { once: true });
    image.src = href;
    frame.replaceChildren(image);
  };
  if (webUrl.test(href)) {
    const button = el("button", "image-load", `加载外部图片 · ${label}`);
    button.type = "button";
    button.onclick = (event) => { event.preventDefault(); load(); };
    frame.replaceChildren(button);
  } else {
    load();
  }
}

function copyButton(text, label, title) {
  const button = el("button", "copy-button");
  button.type = "button";
  button.title = title;
  button.setAttribute("aria-label", title);
  const glyph = icon("copy");
  const caption = el("span", "", label);
  button.append(glyph, caption);
  let timer;
  button.onclick = async () => {
    let copied;
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch {
      copied = false;
    }
    clearTimeout(timer);
    const result = copied ? "已复制" : "复制失败";
    button.dataset.feedback = copied ? "success" : "error";
    if (copied) glyph.querySelector("use")?.setAttribute("href", "assets/icons.svg?v=2#check");
    caption.textContent = result;
    button.setAttribute("aria-label", result);
    timer = setTimeout(() => {
      delete button.dataset.feedback;
      glyph.querySelector("use")?.setAttribute("href", "assets/icons.svg?v=2#copy");
      caption.textContent = label;
      button.setAttribute("aria-label", title);
    }, 1700);
  };
  return button;
}

function renderMarkdown(container, text, streaming = false) {
  if (!markdownParser) {
    container.textContent = text;
    return;
  }
  container.innerHTML = markdownParser.render(text);
  if (streaming) return;
  container.querySelectorAll(".markdown-image[data-source]").forEach(showMarkdownImage);
  container.querySelectorAll("pre > code").forEach((code) => {
    const pre = code.parentElement;
    const frame = el("div", "code-frame");
    const toolbar = el("div", "code-toolbar");
    const label = [...code.classList].find((name) => name.startsWith("language-"))?.slice(9) || "纯文本";
    toolbar.append(el("span", "", label), copyButton(code.textContent, "复制", "复制代码"));
    pre.before(frame);
    frame.append(toolbar, pre);
  });
  container.querySelectorAll("table").forEach((table) => {
    const wrap = el("div", "table-scroll");
    wrap.tabIndex = 0;
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", "表格");
    table.before(wrap);
    wrap.appendChild(table);
  });
}
