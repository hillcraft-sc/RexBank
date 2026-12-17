# AI

Three parts of the app use AI: the **Ask tab** (questions about your money, answered from your own data with
read-only lookups), **category suggestions** for purchases stuck in "Other", and the **monthly written review**
on the Advisor tab. Everything else (accounts, spending, the month plan, goals, net worth, the money score, the
tips, the quarterly check-up, reminders) is plain arithmetic and works without it.

AI is **off until the server's admin turns it on**. One service does all three parts, and you choose it.

## Turning it on

Signed in as an admin, open **This server** and, under **AI**:

1. Pick a service (below), and paste its key if it needs one.
2. Press **List its models** and choose the model that answers. Optionally choose a quicker, cheaper one for
   simple questions and category suggestions.
3. For services other than Claude, optionally enter prices (dollars per million tokens in and out, from the
   service's price list), so spending is counted and the monthly limits apply.
4. Press **Try it and turn on**. The app asks each model a one-word question first; nothing is saved if that
   fails. The settings, key included, are kept encrypted in the server's database, and the key never comes back
   to a web page.

Then, under **Paid services**, choose whether every household may use it or only the ones you tick. Each
household's owner can still switch AI off for their household in Settings, under AI.

Or set it in the server's `.env` instead (it then wins over the page, which shows it read-only):

```sh
AI_SERVICE=chatgpt          # claude, chatgpt, gemini, ollama, lmstudio or other
AI_API_KEY=sk-...
AI_MODEL=...                # the model that answers
AI_QUICK_MODEL=...          # optional
# AI_BASE_URL=...           # filled in for each service but "other"
# AI_PRICE_INPUT=  AI_PRICE_OUTPUT=   AI_NAME=
```

An install from before this choice existed, with `ANTHROPIC_API_KEY` in its `.env`, keeps working: that key
means Claude.

## The services

| Service | Key from | Notes |
|---|---|---|
| **Claude** | console.anthropic.com, API keys | Opus 5.5 answers, Sonnet 5.5 handles simple questions; prices are built in. |
| **ChatGPT** | platform.openai.com, API keys | Pick a model from the list. |
| **Gemini** | aistudio.google.com, Get API key | Through Google's OpenAI-compatible address. |
| **Ollama** | none | A model on your own computer: free, and nothing leaves your network. |
| **LM Studio** | none | The same, with LM Studio's server. |
| **Another service** | that service | Anything that speaks OpenAI's API: OpenRouter, Groq, Mistral, Azure OpenAI, GitHub Models, vLLM and others. Give its address (usually ending in `/v1`), a key if it needs one, and a name for the pages. |

A key for the app should be one made just for it, with a monthly spending limit set at the service. The app
also has its own limits: `AI_CHAT_MONTHLY_BUDGET` for each household (default $20) and `AI_SERVER_MONTHLY_BUDGET`
for the whole server. They count dollars, so they apply to Claude, to local models (always $0) and to any
service you entered prices for; without prices the app counts the tokens but can't stop at a dollar amount.

Chat subscriptions such as Claude Pro or ChatGPT Plus can't be used here: the app uses API keys, which each
service bills separately, by use.

## A model on your own computer

Ollama and LM Studio run a model on your own hardware. The app reaches it from its container:

- **Same computer as the app's Docker:** the address is filled in (`http://host.docker.internal:11434/v1` for
  Ollama, `:1234` for LM Studio; the compose files map that name on Linux too).
- **Another computer on your network:** use its address, for example `http://10.0.0.20:11434/v1`. Plain
  `http://` is accepted only for addresses on your own network (private ranges, `.local`, single names such as a
  compose service, and the 100.64.0.0/10 range Tailscale uses); anything on the internet needs `https://`.
- **Let it accept connections from the container:** start Ollama with `OLLAMA_HOST=0.0.0.0` (it listens only
  on its own computer otherwise), or turn on "Serve on Local Network" in LM Studio's server settings.
- **Pick a model that can use tools**, or the Ask tab can't look anything up: for example GPT-OSS, Qwen 3,
  Llama 3.1 or newer, or Mistral Small. Larger models write better reviews; a small one is fine as the quicker
  model.
- **Give it room to read.** The monthly review sends the household's whole summary (often 10,000 to 40,000
  tokens). Set Ollama's context length to 32,000 or more (`OLLAMA_CONTEXT_LENGTH=32768`, or 65536 for a large
  household), or raise it in LM Studio. A model with too small a context quietly drops the start of what it's
  sent; the app notices and stops the review with a message instead of writing one from half the data.

## What is sent where

- **Ask tab:** your question, the conversation so far, and the results of the lookups the AI makes (totals,
  transactions it searched for, your household profile). Conversations are kept in the household's own
  database.
- **Category suggestions:** only merchant names and your category names. No amounts, dates or accounts.
- **Monthly review:** a summary of the household's money (monthly totals by category, accounts and balances,
  loans, recurring charges, the 40 largest recent purchases, goals, budgets and the household profile) and the
  previous review. The AI gets no tools and can't reach anything else.
- **Never:** bank logins, bank access tokens or the app's keys.

With a cloud service, its privacy terms apply to what it's sent: read them before choosing (some free tiers, such
as a free Gemini API key, may use what you send to improve the service). With a local model, nothing leaves your
network.

## For developers

`ai_provider.py` is the one connection. It speaks two protocols: Claude's own (the `anthropic` package, with
effort, adaptive thinking, prompt caching and server-side fallback) and OpenAI's Chat Completions (the `openai`
package with a base address), which every other service uses. Conversations are stored in Claude's message
format, and the OpenAI side converts to and from it, so a conversation carries on when the admin switches
services. `chat.py` (Ask), `tidy.py` (suggestions) and `review.py` (the review, with its instructions in
`prompts/review.md`) all go through it. `smoke/ai_services.py` checks all of it against a fake OpenAI-compatible
service and a stubbed Claude client.
