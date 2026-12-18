# September Flash prompt control

Set `MSWEA_PROMPT_VERSION=legacy` in the **host runner process environment before model construction**, with the usual `swelsp_native_tools: true` configuration (or `MSWEA_SWELSP_NATIVE_TOOLS=1`). This switch is implemented in the vendored mini-swe-agent `LitellmModel` chat-completions path and `DefaultAgent`. It is independent of the selected model name. Example prefix for the existing approved runner command:

```sh
MSWEA_PROMPT_VERSION=legacy MSWEA_SWELSP_NATIVE_TOOLS=1 <existing-runner-command>
```

Unset the variable or set `MSWEA_PROMPT_VERSION=current` for existing behavior. `current` preserves the supplied system and observation templates, including any custom overrides; it does not force a new default. Unknown values fail before querying the model. A legacy request without native SWELSP enabled also fails, avoiding a semantic prompt paired with bash-only tools.

Legacy replaces three components together:

- System template from the September Flash trajectory: 5559 template characters, rendered 5558 characters, including the Redis example.
- Historical native definitions of `get_code_overview`, `read_def`, and `find_refs`, including nested parameter descriptions. Bash is unchanged.
- Historical observation template: output length **less than 10000 characters** is retained; at 10000 and above, the original warning and head5000/tail5000 formatting apply. Raw trajectory output remains complete.

The model freezes its selection at construction, and DefaultAgent uses that selection. Changing the environment afterward does not change that model's prompt version. Model trajectory metadata records `info.config.prompt_version=legacy`, while the effective agent/model templates are serialized normally. Current metadata remains unchanged.

The switch changes request content only. It does not revert runtime tools, indexing, parsing, retries, hooks, model settings, instance/error templates, or experiment selection. Existing extra-tool gates (trace_analysis, etc.) remain in force; for a historical four-tool comparison disable those gates separately in the approved experiment configuration. Other model transports or custom agents bypassing these classes are not covered. Frozen experiment copies must incorporate this patch into a new freeze; merely setting the flag on an older copy has no effect. Do not modify in-flight freezes.

Provenance: an independent audit verified all 300 September Flash selected trajectories and exported `flash-representative.json`, plus native tools from revision `0d693631dae4ad590629387643df0e901107b9cd`, file `vendor/mini-swe-agent/src/minisweagent/models/utils/symcli_native_toolcall.py`. The embedded Python constants preserve these strings/JSON objects exactly and require no external artifacts at runtime. Historical fixtures under `tests/legacy_flash_fixtures` support offline equality and request-boundary tests. This is not a claim that new model outcomes reproduce historical results.
