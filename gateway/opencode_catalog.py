CATALOG_URL = "https://opencode.ai/inference/v1/models"
OPENCODE_BASE = "https://opencode.ai/inference/openai/v1"


GO_BASE = "https://opencode.ai/inference/go/openai/v1"


def compatible_models(catalog, base=OPENCODE_BASE):
    result = []
    for model in catalog.get("data", []):
        api = model.get("api", {}).get("chat-completions", {})
        tools = model.get("capabilities", {}).get("tools", {})
        prices = model.get("cost", {}).get("text", {})
        paid = any(prices.get(kind, {}).get("price", 0) > 0 for kind in ("input", "output"))
        if (model.get("type") == "chat" and tools.get("supported") is True
                and api.get("base_url") == base and (paid or base == GO_BASE)):
            result.append(model["id"])
    return sorted(result)
