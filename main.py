"""rifapp: minimal Claude API starter."""

import sys

import anthropic

MODEL = "claude-opus-5-5"


def ask(client: anthropic.Anthropic, prompt: str) -> str:
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        # Opus 5.5 defaults to "medium" effort; set it explicitly.
        output_config={"effort": "medium"},
        # If a safety classifier declines, the API retries on Anthropic's
        # recommended fallback model inside the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system="You are the assistant for rifapp, a raffle (rifa) app.",
        messages=[{"role": "user", "content": prompt}],
    )

    if response.stop_reason == "refusal":
        category = response.stop_details.category if response.stop_details else None
        return f"[declined, category={category}]"

    text = "".join(b.text for b in response.content if b.type == "text")
    if response.stop_reason == "max_tokens":
        text += "\n[truncated: hit max_tokens]"
    return text


def main() -> None:
    prompt = " ".join(sys.argv[1:]) or "Give me three fun name ideas for a charity raffle."
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment

    try:
        print(ask(client, prompt))
    except anthropic.AuthenticationError:
        sys.exit("Invalid or missing API key. Set ANTHROPIC_API_KEY.")
    except anthropic.RateLimitError:
        sys.exit("Rate limited. Try again shortly.")
    except anthropic.APIStatusError as e:
        sys.exit(f"API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        sys.exit("Network error. Check your connection.")


if __name__ == "__main__":
    main()
