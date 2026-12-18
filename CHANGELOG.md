# Changelog

## Unreleased

- A new conversation chain is named `Conversation fallback` by default, not `CONVERSATION fallback`.

## 0.5.0

- Speech-to-text chains: **Pass on an empty transcription**, per engine. An engine that only knows a fixed set of sentences, such as speech-to-phrase, returns an empty transcription when it does not recognise what it heard, so a misheard command never reached the next engine. With the option on, that engine hands the audio on without being counted as failing. See [Closed-vocabulary engines](docs/stt.md#closed-vocabulary-engines).
- Each engine gets the whole timeout. When the text or audio was already complete, the timeout was shared by the whole chain: a primary that took most of it to fail (an unreachable host takes about 3 s) left the next engines too little to answer, and the request failed although a fallback was working. Reported in #2 and fixed in #1, thanks @isaackehle and @andrzejsantocki.

## 0.4.1

- Diagnostics: the values of an engine's options are redacted, except the voice. They are free-form, so one could be a secret.

## 0.4.0

- The speak action: `pre_announce` asks Music Assistant players for their chime before the message. Music Assistant plays none for the action's addresses on its own, because it only recognises those of `tts.speak`.

## 0.3.0

- **The speak action.** `entity_fallback.speak` says a message on media players and fails when it was not delivered: when no audio was produced, when a media player refused, or when one never fetched the audio. It returns each media player's outcome and works with any text-to-speech entity. See [The speak action](docs/speak.md).

## 0.2.1

- Conversation chains: the default timeout is 30 s instead of 10 s. Tested live, one agent showed no sign of life for over ten seconds while working normally.
- Conversation chains: when no agent answers, the sentence that is spoken is short and plain; the reasons go to the log.
- Documentation split into one page per topic under `docs/`.

## 0.2.0

- **Conversation chains.** Failover between conversation agents. An agent is only replaced while it has called no tool and produced no text, so nothing is done or said twice.
- **Per-engine forms.** The raw overrides box is gone. Tick "Review each engine's settings" to get one form per engine with its language, voice and timeout, offered from what the engine reports. Existing settings are kept and need no migration.
- **Reorder by dragging.** The engine list can be reordered in place.
- **Repair when an engine no longer exists.** A chain that points at a deleted entity raises a repair naming it. An engine that is only off is not reported; that is what the problem sensor is for.
- **Follows renamed engines.** Changing an engine's entity id updates the chains that use it.
- **Cache clean-up fails soft.** If Home Assistant changes how its TTS cache works, the integration reports it once as a repair and stops trying, and failover carries on.
- **A broken request is not blamed on the engines.** If the text or audio of a request breaks off (the language model fails mid-answer, the microphone disconnects), the request fails without tripping any breaker or trying the other engines with the same broken input.
- **Quieter log.** One warning when an engine starts failing and one line when it works again, instead of a warning after every cooldown.
- Speech-to-text engines with no audio format in common: the chain offers what the first one accepts instead of nothing.
- **Diagnostics.** Download a chain's settings and the state of each engine from its entry.
- **Spanish translation.**
- **Icon.**
- Development: lint and strict type checks in CI; test coverage is measured (96 %); the tests also run weekly against the newest stable and beta Home Assistant. Tested with 2026.11 and 2026.12.

## 0.1.0

First release: failover chains for text-to-speech and speech-to-text, with a circuit breaker, a problem sensor and a "served by" sensor per chain.
