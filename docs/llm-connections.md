# Connect any LLM

Arvex works with your ChatGPT or Claude account, an OpenAI API key, a model on your own computer, or any other LLM API. All agents, workflows, and channels use the connection you choose.

## In the browser

1. Run `arvex gui` and open **General settings**.
2. Under **LLM connection**, choose **Local model** or **Other LLM API**.
3. Choose the service. Enter an address or API key if it asks for one.
4. Choose **Find models**, pick a model, and choose **Connect**.
5. Choose **Test** to confirm that the model can answer in the format agents need.

Connections stay in the list, so you can switch between them with **Use**.

## In the terminal

```sh
arvex setup --llm                                    # choose from a menu
arvex setup --llm ollama --model llama3.2            # a local model
arvex setup --llm openrouter --model VENDOR/MODEL    # asks for the key without showing it
arvex setup --llm custom --url http://192.168.1.20:8000/v1 --name office --model MODEL
arvex models                                         # list models and saved connections
arvex check-provider                                 # send one small test request
arvex setup --llm office                             # switch to a saved connection
arvex setup --forget office                          # remove a connection and its key
```

These commands apply to the current project. Add `--user` to `setup` and `models` to share the connection with every portable agent. A project's own connection comes first.

## Services

| Name | Service | Key |
| --- | --- | --- |
| `ollama` | Ollama on port 11434 | None |
| `lmstudio` | LM Studio on port 1234 | None |
| `llamacpp` | llama.cpp server on port 8080 | None |
| `vllm` | vLLM on port 8000 | None |
| `openrouter` | OpenRouter | `OPENROUTER_API_KEY` |
| `gemini` | Google Gemini | `GEMINI_API_KEY` |
| `anthropic` | Anthropic API key | `ANTHROPIC_API_KEY` |
| `groq` | Groq | `GROQ_API_KEY` |
| `mistral` | Mistral | `MISTRAL_API_KEY` |
| `deepseek` | DeepSeek | `DEEPSEEK_API_KEY` |
| `xai` | xAI | `XAI_API_KEY` |
| `together` | Together AI | `TOGETHER_API_KEY` |
| `custom` | Any other server, given its address | Optional |

If the variable in the last column is set, you don't need to enter the key. For a custom server, `--key-env VARIABLE` reads the key from a variable on every run. Use `--reconnect` to replace a saved key.

A custom server can use the OpenAI Chat Completions protocol (the default, and the one most servers offer), the Anthropic Messages protocol, or Ollama's own. Choose it with `--protocol openai|anthropic|ollama`.

## Choose a local model

Agents must answer every step as JSON and choose tools correctly. Very small or old models often answer in the right format but skip the tools. If that happens, use a larger recent model that was trained for tool use.

- **Memory:** Arvex asks Ollama for a context window that fits the request, because Ollama otherwise cuts long prompts without an error. Longer conversations need more memory. If memory runs out, Arvex retries with a smaller window and then compacts the history to fit. For other servers, set the context size when you start them.
- **Time:** the first answer includes loading the model. Arvex waits up to 10 minutes for a local server, within the agent's own time limit. Raise `timeout_seconds` in the agent's `agent.json` for a slow computer.
- **Images:** attachments need a model that accepts images.

## Which model an agent uses

Project agents use the Fast, Balanced, or Advanced model from **General settings**. A portable agent uses the model in its `agent.json` if the connection can serve it. Model names that belong to a ChatGPT, OpenAI, or Claude account are replaced by the connection's own model on local servers and on the other listed services. An Anthropic API key keeps Claude model names.

## Safety

- Keys are saved in the private settings file (mode 0600), never in an agent's folder, and are not shown again.
- A saved key is sent only to the address it was entered for. Changing the address removes it. Redirects are refused.
- Servers outside your own network must use `https://`.
- Approvals, sandboxing, and tool permissions work the same with every model.
