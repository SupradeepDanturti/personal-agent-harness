import type { Item } from "../../api/client";

export function connectorMatches(query: string, item: Item, capabilities = "") {
  const connected = item.connected === true;
  const tools = Array.isArray(item.tools) ? item.tools as Item[] : undefined;
  const authorized = tools ? tools.some(tool => tool.access === "read" || tool.access === "approval") : connected;
  const configured = item.configured !== false;
  let normalized = query.trim().toLowerCase();
  for (const [phrase, matches] of [["not connected", !connected], ["not configured", !configured]] as const) {
    if (normalized.includes(phrase)) {
      if (!matches) return false;
      normalized = normalized.replaceAll(phrase, " ");
    }
  }
  const status: Record<string, boolean> = { connected, disconnected: !connected, authorized, available: configured, unavailable: !configured, configured };
  const terms = normalized.split(/\s+/).filter(Boolean);
  if (terms.some(term => Object.hasOwn(status, term) && !status[term])) return false;
  const haystack = [item.provider, item.label, item.name, item.category, capabilities,
    ...(Array.isArray(item.reads) ? item.reads : []), ...(Array.isArray(item.writes) ? item.writes : []),
    ...(tools ? tools.flatMap(tool => [tool.name, tool.description, tool.access]) : [])].join(" ").toLowerCase();
  return terms.filter(term => !(Object.hasOwn(status, term))).every(term => haystack.includes(term));
}
