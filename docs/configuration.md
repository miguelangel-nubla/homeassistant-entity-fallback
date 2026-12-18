# Configuration

A chain is created under **Settings → Devices & services → Add integration → Entity Fallback**. You first choose its kind: text-to-speech, speech-to-text or conversation.

[![Add a chain: start setting up Entity Fallback.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=entity_fallback)

Everything except the kind can be changed later with **Configure** on the chain.

[![Open Entity Fallback in your Home Assistant.](https://my.home-assistant.io/badges/integration.svg)](https://my.home-assistant.io/redirect/integration/?domain=entity_fallback)

## The chain

| Field | Default | Meaning |
| :--- | :--- | :--- |
| Name | `TTS fallback`, `STT fallback`, `Conversation fallback` | Names the chain's entities and sets their ids: a text-to-speech chain named `TTS fallback` is `tts.tts_fallback`. See [Entities](entities.md). |
| Engines | | The entities of the chain, in order of preference. The first is the **primary**. Drag to reorder. |
| Timeout | 5 s text-to-speech, 8 s speech-to-text, 30 s conversation | How long an engine may stay silent before the next one is tried. What exactly is timed differs by kind: see [text-to-speech](tts.md#timeout), [speech-to-text](stt.md#timeout) and [conversation](conversation.md#timeout). |
| Cooldown | 300 s | How long a failed engine is skipped. See [the circuit breaker](how-it-works.md#circuit-breaker). |
| Review each engine's settings | off | Continue to one form per engine (below). When off, each engine keeps the settings it has. |

Renaming a chain (from its menu) renames its entities and keeps their ids. If you change the entity id of an engine, the chains that use it follow.

A chain cannot contain another Entity Fallback entity. List the engines in one chain instead.

## Each engine

Every field is optional. An empty field leaves the decision to the chain.

| Field | Kinds | Meaning when set | When empty |
| :--- | :--- | :--- | :--- |
| Language | all | The language to ask this engine for. | The requested language, or the closest one the engine supports (`es_ES` becomes `es`). |
| Voice | text-to-speech | The voice this engine speaks with. | The engine's default voice. |
| Timeout | all | This engine's own timeout. | The chain's timeout. |
| Other options | text-to-speech | Any other options the engine accepts, as YAML. | None. |
| Pass on an empty transcription | speech-to-text | An empty transcription from this engine goes on to the next engine. For engines with a fixed set of sentences: see [Closed-vocabulary engines](stt.md#closed-vocabulary-engines). | An empty transcription is the answer. |

Languages and voices are listed from what the engine reports. Both also accept typed values, because an engine that is off reports nothing. The voice list is for the language that was set when the form opened: after changing the language, save and open the form again to pick from that language's voices.

## The chain looks like its primary

A chain presents what its first engine presents, so it can replace that engine wherever it was used:

- **Languages.** Callers use the primary's language codes. If the primary calls Spanish `es-ES` and a fallback calls it `es_ES`, send `es-ES`; the chain translates for the fallback.
- **Voices and options** (text-to-speech). A request's options, such as the voice, go to the primary only: a voice name means nothing to another engine. A fallback speaks with the voice set in its own form.
- **Streaming and features** (conversation). The chain says it streams and controls devices if its primary does.

Changing which engine is first changes what the chain accepts. Check the pipelines and `tts.speak` calls that name a language or a voice.

The chain remembers what its primary presents across restarts. If the primary's integration fails to load (its server is off when Home Assistant starts), requests that use the primary's language codes are still accepted and served by the next engine.
