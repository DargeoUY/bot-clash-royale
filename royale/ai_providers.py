"""Request and usage formats for the supported AI providers."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    label: str
    model: str
    maximum_output: int
    rates: tuple[int, int, int]  # Input, cached input, output, in thousandths of USD per million tokens.

    def cost(self, input_tokens, cached_tokens, output_tokens):
        plain, cached, output = self.rates
        return ((input_tokens - cached_tokens) * plain + cached_tokens * cached + output_tokens * output + 999) // 1000

    def reserve(self):
        return self.cost(4096, 0, self.maximum_output)


DEFAULT_PROVIDER = "deepseek"
PROVIDERS = {
    "deepseek": Provider("DeepSeek", "deepseek-flash", 64, (300, 6, 1200)),
    "groq": Provider("Groq", "openai/gpt-oss-20b", 384, (75, 37, 300)),
    "gemini": Provider("Gemini", "gemini-3.1-flash-lite", 256, (250, 25, 1500)),
}


def request_parts(provider, key, system, question, actions):
    spec = PROVIDERS[provider]
    schema = {"type": "object", "properties": {"accion": {"type": "string", "enum": list(actions)}},
              "required": ["accion"], "additionalProperties": False}
    if provider == "gemini":
        return (
            f"https://generativelanguage.googleapis.com/v1beta/models/{spec.model}:generateContent",
            {"x-goog-api-key": key},
            {"systemInstruction": {"parts": [{"text": system}]},
             "contents": [{"role": "user", "parts": [{"text": question}]}],
             "generationConfig": {"maxOutputTokens": spec.maximum_output, "temperature": 0,
                                  "responseMimeType": "application/json", "responseJsonSchema": schema,
                                  "thinkingConfig": {"thinkingLevel": "MINIMAL"}}},
        )

    headers = {"Authorization": f"Bearer {key}"}
    body = {"model": spec.model, "messages": [{"role": "system", "content": system},
                                            {"role": "user", "content": question}],
            "temperature": 0, "stream": False}
    if provider == "groq":
        body.update(max_completion_tokens=spec.maximum_output, reasoning_effort="low", response_format={
            "type": "json_schema", "json_schema": {"name": "clan_command", "strict": True, "schema": schema}
        })
        return "https://api.groq.com/openai/v1/chat/completions", headers, body
    body.update(max_tokens=spec.maximum_output, thinking={"type": "disabled"}, response_format={"type": "json_object"})
    return "https://api.deepseek.com/chat/completions", headers, body


def usage_counts(provider, data):
    if not isinstance(data, dict):
        return None
    if provider == "gemini":
        usage = data.get("usageMetadata")
        if not isinstance(usage, dict):
            return None
        inputs = usage.get("promptTokenCount")
        outputs = usage.get("candidatesTokenCount", 0)
        hits = usage.get("cachedContentTokenCount", 0)
        thoughts = usage.get("thoughtsTokenCount", 0)
        if type(outputs) is not int or type(thoughts) is not int or min(outputs, thoughts) < 0:
            return None
        outputs += thoughts
    else:
        usage = data.get("usage")
        if not isinstance(usage, dict):
            return None
        inputs = usage.get("prompt_tokens")
        outputs = usage.get("completion_tokens")
        details = usage.get("prompt_tokens_details")
        hits = (details.get("cached_tokens", 0) if isinstance(details, dict) else 0)
        if provider == "deepseek":
            hits = usage.get("prompt_cache_hit_tokens", hits)
    if any(type(value) is not int or not 0 <= value <= 1_000_000 for value in (inputs, outputs)):
        return None
    cached = min(inputs, hits) if type(hits) is int and hits >= 0 else 0
    return inputs, cached, outputs


def response_text(provider, data):
    if provider == "gemini":
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(part.get("text", "") for part in parts if not part.get("thought"))
    return data["choices"][0]["message"]["content"]
