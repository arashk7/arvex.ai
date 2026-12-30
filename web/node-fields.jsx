import React, { useEffect, useRef, useState } from "react";

export function JsonField({ label, value, onChange, help }) {
  const serialized = JSON.stringify(value, null, 2) ?? "";
  const [text, setText] = useState(serialized);
  const [invalid, setInvalid] = useState(false);
  const applied = useRef(serialized);
  useEffect(() => {
    if (applied.current !== serialized) {
      applied.current = serialized; setText(serialized); setInvalid(false);
    }
  }, [serialized]);
  function change(next) {
    setText(next);
    try {
      const parsed = JSON.parse(next);
      onChange(parsed);
      applied.current = JSON.stringify(parsed, null, 2);
      setInvalid(false);
    } catch { setInvalid(true); }
  }
  return <label>{label}<textarea aria-label={label} value={text} rows={4} spellCheck={false} aria-invalid={invalid}
    onChange={event => change(event.target.value)} />
    {invalid && <small role="alert">Enter valid JSON of the required shape.</small>}
    {help && <small>{help}</small>}
  </label>;
}

export function SchemaFields({ schema, values, update, requiredOnly = false }) {
  const properties = schema?.properties || {};
  const required = new Set(schema?.required);
  const keys = requiredOnly ? [...required] : Object.keys(properties);
  return keys.map(key => {
    const spec = properties[key] || {};
    const value = values[key];
    const label = spec.title || key.replaceAll("_", " ");
    const change = item => {
      const next = { ...values };
      if (item === undefined) delete next[key];
      else next[key] = item;
      update(next);
    };
    if (spec.enum?.every(value => typeof value === "string")) {
      return <label key={key}>{label}<select value={value ?? ""} onChange={event => change(event.target.value || undefined)}>
        <option value="">Select</option>{spec.enum.map(item => <option key={item}>{item}</option>)}</select></label>;
    }
    if (spec.type === "boolean" && required.has(key)) return <label key={key}>{label}
      <select value={value === undefined ? "" : String(value)} onChange={event => change(event.target.value ? event.target.value === "true" : undefined)}>
        <option value="">Select</option><option value="true">Yes</option><option value="false">No</option>
      </select></label>;
    if (spec.type === "boolean") return <label key={key} className="wf-check">
      <input type="checkbox" checked={value ?? spec.default ?? false} onChange={event => change(event.target.checked)} />{label}
    </label>;
    if (spec.type === "string") return <label key={key}>{label}
      {key === "instructions" ? <textarea value={value ?? ""} onChange={event => change(event.target.value)} />
        : <input value={value ?? ""} placeholder={spec.default} onChange={event => change(event.target.value)} />}</label>;
    if (spec.type === "integer" || spec.type === "number") return <label key={key}>{label}
      <input type="number" min={spec.minimum} max={spec.maximum} step={spec.type === "integer" ? "1" : "any"}
        value={value ?? ""} placeholder={spec.default} onChange={event => change(event.target.value ? Number(event.target.value) : undefined)} /></label>;
    if (key === "tools") return <JsonField key={key} label="Allowed tools" value={value || []}
      onChange={change} help="A JSON array of registered tool names." />;
    return <JsonField key={key} label={label} value={value}
      onChange={change} help={spec.description} />;
  });
}

