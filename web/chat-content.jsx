import React, { useEffect, useRef, useState } from "react";
import { Download, FileText, X } from "lucide-react";

const imageTypes = new Map([["png", "image/png"], ["jpg", "image/jpeg"], ["jpeg", "image/jpeg"], ["webp", "image/webp"]]);
const imageFormats = new Set(imageTypes.values());
const isImage = (item) => imageFormats.has(item.media_type);
const dataUrl = (item) => `data:${item.media_type};base64,${item.data}`;

export async function readAttachments(files, existing, { textOnly = false } = {}) {
  const selected = Array.from(files, (file) => ({
    file,
    media_type: imageFormats.has(file.type) ? file.type
      : imageTypes.get(file.name.split(".").at(-1).toLowerCase()) || "text/plain",
  }));
  const all = [...existing, ...selected.map(({ file, media_type }) => ({ size: file.size, media_type }))];
  if (textOnly && all.some(isImage)) throw new Error("This agent accepts UTF-8 text attachments.");
  if (all.length > 3) throw new Error("Attach up to three files.");
  if (all.some((item) => item.size > 4 * 1024 * 1024) || all.reduce((size, item) => size + item.size, 0) > 6 * 1024 * 1024) {
    throw new Error("Images can be up to 4 MiB each and 6 MiB combined.");
  }
  if (all.filter((item) => !isImage(item)).reduce((size, item) => size + item.size, 0) > 8000) {
    throw new Error("UTF-8 text files can be up to 8,000 bytes combined.");
  }
  return Promise.all(selected.map(({ file, media_type }) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: file.name, size: file.size, media_type, data: reader.result.split(",", 2)[1] });
    reader.onerror = () => reject(new Error(`Could not read ${file.name}.`));
    reader.readAsDataURL(file);
  })));
}

export function ChatAttachment({ item, path, api }) {
  const root = useRef(null);
  const viewer = useRef(null);
  const [data, setData] = useState(item.data);
  const [error, setError] = useState("");
  const [loadImage, setLoadImage] = useState(false);
  const image = isImage(item);
  const url = path + "/attachments/" + encodeURIComponent(item.id || "");
  useEffect(() => {
    if (!image || item.data) return;
    if (!("IntersectionObserver" in window)) { setLoadImage(true); return; }
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) { setLoadImage(true); observer.disconnect(); }
    }, { rootMargin: "200px" });
    observer.observe(root.current);
    return () => observer.disconnect();
  }, [image, item.data]);
  useEffect(() => {
    if (!loadImage) return;
    const request = new AbortController();
    api(url, { signal: request.signal }).then(
      (file) => { if (!request.signal.aborted) setData(file.data); },
      (failure) => { if (!request.signal.aborted) setError(failure.message); },
    );
    return () => request.abort();
  }, [loadImage, api, url]);
  async function download() {
    try {
      const file = data !== undefined ? { ...item, data } : await api(url);
      const link = document.createElement("a");
      link.href = dataUrl(file);
      link.download = file.name;
      link.click();
    } catch (failure) { setError(failure.message); }
  }
  return image ? <figure ref={root} className="chat-image">
    {data ? <button type="button" className="chat-image-button" aria-label={`View ${item.name}`} onClick={() => viewer.current?.showModal()}>
      <img src={dataUrl({ ...item, data })} alt={item.name} onError={() => setError("Image preview unavailable.")} />
    </button> : !error && <span className="field-note" role="status">Loading {item.name}…</span>}
    <figcaption><span>{item.name}</span><button type="button" className="quiet-button" onClick={download} aria-label={`Download ${item.name}`}>
      <Download size={13} />Download</button></figcaption>{error && <span className="error" role="alert">{error}</span>}
    <dialog ref={viewer} className="image-viewer" aria-label={`Image preview: ${item.name}`}
            onClick={(event) => { if (event.target === event.currentTarget) viewer.current.close(); }}>
      <div className="image-viewer-body"><header><strong>{item.name}</strong>
        <button type="button" className="icon-button" aria-label="Close image preview" onClick={() => viewer.current.close()}><X size={18} /></button></header>
        {data && <img src={dataUrl({ ...item, data })} alt={item.name} />}
        <button type="button" className="quiet-button" onClick={download}><Download size={14} />Download image</button>
      </div>
    </dialog>
  </figure> : <div className="chat-file">
    <button type="button" className="quiet-button" onClick={download} title="Download attachment"><FileText size={14} />{item.name}</button>
    {error && <span className="error" role="alert">{error}</span>}
  </div>;
}

function inlineCode(text) {
  return text.split(/(`[^`\n]+`)/).map((part, index) => part.startsWith("`") && part.endsWith("`") && part.length > 2
    ? <code key={index}>{part.slice(1, -1)}</code> : part);
}

function cells(line) {
  const row = line.trim();
  if (!row.includes("|")) return [];
  return row.replace(/^\||(?<!\\)\|$/g, "").split(/(?<!\\)\|/).map((value) => value.trim().replaceAll("\\|", "|"));
}

export function ChatContent({ content }) {
  const lines = content.split(/\r?\n/);
  const blocks = [];
  let text = [];
  function flush() {
    if (!text.length) return;
    const paragraph = text.join("\n").trim();
    if (paragraph) blocks.push(<p key={blocks.length}>{inlineCode(paragraph)}</p>);
    text = [];
  }
  for (let index = 0; index < lines.length;) {
    const fence = lines[index].match(/^ {0,3}(`{3,}|~{3,})([^\s`~]*)\s*$/);
    if (fence) {
      flush();
      const marker = fence[1][0], width = fence[1].length;
      const language = fence[2];
      const code = [];
      index++;
      while (index < lines.length && !(lines[index].trim().startsWith(marker.repeat(width)) &&
          [...lines[index].trim()].every((char) => char === marker))) code.push(lines[index++]);
      if (index < lines.length) index++;
      blocks.push(<div className="chat-code" key={blocks.length}>
        {language && <span>{language}</span>}<pre tabIndex={0}><code>{code.join("\n")}</code></pre>
      </div>);
      continue;
    }

    const header = cells(lines[index]), rule = cells(lines[index + 1] || "");
    if (header.length && header.length === rule.length && rule.every((value) => /^:?-{3,}:?$/.test(value))) {
      flush();
      index += 2;
      const rows = [];
      while (index < lines.length) {
        const row = cells(lines[index]);
        if (row.length !== header.length) break;
        rows.push(row);
        index++;
      }
      const alignment = rule.map((value) => value.endsWith(":") ? value.startsWith(":") ? "center" : "right" : "left");
      blocks.push(<div className="chat-table" key={blocks.length}><table>
        <thead><tr>{header.map((heading, column) => <th key={column} scope="col" style={{ textAlign: alignment[column] }}>{inlineCode(heading)}</th>)}</tr></thead>
        <tbody>{rows.map((row, i) => <tr key={i}>{row.map((value, column) => <td key={column} style={{ textAlign: alignment[column] }}>{inlineCode(value)}</td>)}</tr>)}</tbody>
      </table></div>);
      continue;
    }
    text.push(lines[index++]);
  }
  flush();
  return <div className="message-content">{blocks}</div>;
}
