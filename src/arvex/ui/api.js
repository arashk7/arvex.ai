const launch = new URLSearchParams(location.hash.slice(1)).get("token");
if (launch) {
  sessionStorage.setItem("arvex-agent-token", launch);
  history.replaceState(null, "", location.pathname + location.search);
}
const token = sessionStorage.getItem("arvex-agent-token");

export const byId = (id) => document.getElementById(id);

export function text(tag, value) {
  const element = document.createElement(tag);
  element.textContent = value;
  return element;
}

export async function request(path, data) {
  const response = await fetch(path, {
    method: data === undefined ? "GET" : "POST",
    headers: { Authorization: "Bearer " + (token || ""), ...(data === undefined ? {} : { "Content-Type": "application/json" }) },
    body: data === undefined ? undefined : JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}
