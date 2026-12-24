AUTH = {"Authorization": "Bearer sk-synckey-test"}
CHAT = "/v1/chat/completions"
BODY = {"model": "groq/llama-3.3-70b-versatile", "messages": []}
URL = "https://api.groq.com/openai/v1/chat/completions"


def add_key(ctx, provider="groq", **kwargs):
    return ctx.db.add_key(provider, "private-label", ctx.box.seal("private-secret"), **kwargs)
