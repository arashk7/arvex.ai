import React, { useEffect, useState } from "react";
import { ChevronRight, FileText, Folder } from "lucide-react";

export function DirectoryEntries({ api, endpoint = "/v1/workbench/files", path = ".", onOpen }) {
  const [page, setPage] = useState({ entries: [], loading: true });
  const [cursor, setCursor] = useState("");
  useEffect(() => {
    const request = new AbortController();
    const query = new URLSearchParams({ path, after: cursor });
    api(endpoint + "?" + query, { signal: request.signal }).then(
      (data) => {
        if (!request.signal.aborted) setPage((current) => ({
          entries: cursor ? [...current.entries, ...data.entries] : data.entries,
          next: data.next_after, loading: false,
        }));
      },
      (error) => { if (!request.signal.aborted) setPage((current) => ({ ...current, error: error.message, loading: false })); },
    );
    return () => request.abort();
  }, [api, endpoint, path, cursor]);
  return <ul className="project-file-list">
    {page.entries.map((entry) => {
      const directory = entry.endsWith("/");
      const name = directory ? entry.slice(0, -1) : entry;
      const relative = path === "." ? name : path + "/" + name;
      const fileLabel = <><FileText size={14} /><span>{name}</span></>;
      return <li key={entry}>{directory
        ? <FolderEntries api={api} endpoint={endpoint} name={name} path={relative} onOpen={onOpen} />
        : onOpen ? <button type="button" className="project-file-row" title={relative}
            onClick={(event) => { if (!event.detail || matchMedia("(pointer: coarse)").matches) onOpen(relative); }}
            onDoubleClick={() => onOpen(relative)}>{fileLabel}</button>
          : <div className="project-file-row" title={relative}>{fileLabel}</div>}</li>;
    })}
    {page.loading && <li className="project-file-note" role="status">Loading…</li>}
    {page.error && <li className="project-file-note error" role="alert">{page.error}</li>}
    {!page.loading && !page.error && !page.entries.length && <li className="project-file-note">Empty folder</li>}
    {page.next && !page.loading && !page.error && <li><button type="button" className="project-file-row" onClick={() => {
      setPage((current) => ({ ...current, loading: true }));
      setCursor(page.next);
    }}>Load more</button></li>}
  </ul>;
}

function FolderEntries({ api, endpoint, name, path, onOpen }) {
  const [expanded, setExpanded] = useState(false);
  return <details onToggle={(event) => setExpanded(event.currentTarget.open)}>
    <summary className="project-file-row" title={path}><ChevronRight size={12} /><Folder size={14} /><span>{name}</span></summary>
    {expanded && <DirectoryEntries api={api} endpoint={endpoint} path={path} onOpen={onOpen} />}
  </details>;
}

export function FilePreview({ api, path }) {
  const [preview, setPreview] = useState({});
  useEffect(() => {
    const request = new AbortController();
    api("/v1/workbench/file?" + new URLSearchParams({ path }), { signal: request.signal }).then(
      (data) => { if (!request.signal.aborted) setPreview(data); },
      (error) => { if (!request.signal.aborted) setPreview({ error: error.message }); },
    );
    return () => request.abort();
  }, [api, path]);
  return <div className="file-preview">
    <div className="file-preview-path">{path}</div>
    {preview.error ? <p className="error" role="alert">{preview.error}</p> : preview.text === undefined
      ? <p role="status">Loading file…</p> : <pre tabIndex={0} aria-label="File contents">{preview.text || "Empty file"}</pre>}
  </div>;
}
