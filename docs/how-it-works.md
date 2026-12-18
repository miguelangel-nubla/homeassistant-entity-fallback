# How failover works

These rules hold for every chain. What differs by kind is on its own page: [text-to-speech](tts.md), [speech-to-text](stt.md), [conversation agents](conversation.md).

## A request

1. The request goes straight to the first engine that is not being skipped. Nothing is checked beforehand, so a healthy chain adds no delay.
2. If that engine fails, the next one is given the same request.
3. The first engine that answers serves the request.
4. If none answers, the request fails as it would with a single engine.

An engine fails when:

- its entity does not exist or is unavailable;
- it raises an error;
- it returns no audio, or an error instead of a result;
- it stays silent longer than the timeout.

A request whose own input breaks off (the language model fails halfway through the text, the microphone disconnects) is not a failure of the engine. The request fails, no engine is blamed, and the others are not tried with the same broken input.

## What the chain can tell apart

What an engine gives back is one of three things, and the chain treats each one differently:

| The engine gives | For example | The chain |
| :--- | :--- | :--- |
| An error | It raises an error, returns an error result or no audio, or times out. | Tries the next engine. |
| Nothing | An empty transcription. | Returns it, unless the engine is set to [pass it on](stt.md#closed-vocabulary-engines) (speech-to-text only). |
| An answer | Text, audio, an agent's reply. | Returns it. |

An answer is not checked. An engine that is not sure still answers with its best guess: speech-to-text that misheard, or an agent that says ["I did not understand"](conversation.md#an-error-answer-is-still-an-answer). The chain receives the same thing whether the engine was sure or guessing, because Home Assistant passes on the text without a score of how sure the engine was. So a wrong guess never triggers failover.

What can help is a setting in the engine itself that turns a weak guess into nothing or an error. The chain then sees that, and acts on it as the table says. If the engine has no such setting, Entity Fallback cannot tell its guesses from its answers.

## Timeouts

The timeout is an **idle** timeout, not a limit on the whole request. A language model that is slow to write, or a person who talks for a long time, is not held against the engine. Each engine gets the whole timeout from when it is tried, so time spent on engines that failed before it is not held against it either. Each kind defines what "silent" means; the defaults are in [Configuration](configuration.md#the-chain).

## Circuit breaker

A failed engine is skipped for the cooldown, so an engine that hangs costs one timeout and not one per request.

- After the cooldown, the next request tries the engine again. If it answers, it is back in use; if not, it is skipped for another cooldown.
- A skipped engine is still used as a last resort, when every other engine has failed too.
- Skips are forgotten when Home Assistant restarts or the chain's settings change.

## Knowing that it happened

Failover hides an outage from whoever is listening. So that it does not hide it from you, each chain has a problem sensor and a "served by" sensor: see [Entities](entities.md).

The log gets one warning when an engine starts failing and one line when it works again.

## What it relies on

The chain calls its engines, and cleans the text-to-speech cache, through parts of Home Assistant that are not a public API. A Home Assistant release can break them. The tests in this repository run every week against the newest stable and beta releases to catch that early, and the cache clean-up [reports itself](troubleshooting.md#repairs) instead of failing. The [speak action](speak.md) creates its speech through the text-to-speech manager in the same way.
