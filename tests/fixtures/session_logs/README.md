The Codex 0.164 samples retain the earlier multi-request counting and recovery cases.

The `codex-0.167.0-*` samples were recorded on macOS on 2026-11-26 by the real
Codex CLI 0.167.0 against an owned local Responses API stand-in, with an isolated
CODEX_HOME and no provider credentials. The stand-in reported input 1000, cached
input 100 and output 10 for the first request, and twice that for the second.
The full session ran `echo hi` and returned normally. The killed session ran
`echo hi`, then was stopped (SIGTERM) while its second request waited for a
reply. The cut session was stopped (SIGTERM) while the `sleep 30` its first
request asked for ran, so Codex wrote that request's `token_usage_record` but
never its `token_count`. These are Codex's resulting rollout records, not
handwritten token-count events.

Only timestamps, event kinds, session IDs, CLI versions and token data
(`token_count` and `token_usage_record`) remain. Instructions, messages, tool
arguments/results, paths and environment values were removed. The older samples
remain useful format coverage.
