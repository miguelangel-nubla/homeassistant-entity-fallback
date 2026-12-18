# Speech-to-text chains

The shared rules are in [How failover works](how-it-works.md). This page is what is specific to speech-to-text.

## Timeout

The clock starts with the first audio the engine receives and restarts with every further piece. The engine fails if that long passes after the audio has stopped without a transcription.

## The same audio for every engine

The audio is kept while it streams to the first engine. If that engine fails, the next one is given the audio from its start and then follows the live stream.

## Results

- An empty transcription is a result (nobody spoke), not a failure, unless the engine is set to [pass it on](#closed-vocabulary-engines).
- Only the final transcription is returned. Partial transcripts from an engine are not passed on.

## Closed-vocabulary engines

Some engines only know a fixed set of sentences. [Speech-to-phrase](https://github.com/OHF-Voice/speech-to-phrase) returns an empty transcription when it hears words it does not know, the same as when nobody spoke. So a command it misheard would never reach an engine that could have understood it.

Turn on **Pass on an empty transcription** in that engine's form (tick "Review each engine's settings" on the chain). Then an empty transcription from it hands the same audio to the next engine:

- It is not a failure. The engine is not skipped, the problem sensor stays off, and the next request goes to it first again.
- The "served by" sensor shows the engine that heard something.
- If no later engine hears anything either, or they all fail, the result is the empty transcription: nobody spoke.

Leave it off for open-vocabulary engines such as Whisper or a cloud service. Their empty transcription does mean silence, and passing silence on adds a delay and gives the next engine a chance to make up words from noise.

### When it guesses

Speech-to-phrase does not return nothing for every request it does not know. It compares what it heard with its sentences, and a match that is close enough comes back as that sentence: "what's the weather tomorrow" may come out as "what's the weather". That is an answer, not nothing, so the chain returns it and the next engine is never asked. See [What the chain can tell apart](how-it-works.md#what-the-chain-can-tell-apart).

Speech-to-phrase 2 can be made stricter. Lower the **score gate** in its settings: a match that scores above the gate comes back empty, and this option then passes it on. Its debug mode shows the score of each request, to find a gate that keeps your commands and rejects the rest. In speech-to-phrase 1 (up to 1.4.3), how close a match must be is fixed in its code.

If many of your requests fall outside the engine's sentences, put an open-vocabulary engine first instead.

## Audio formats

The chain accepts the formats that every one of its engines accepts. If the engines have none in common, it accepts what the first one does, and an engine that cannot take the audio of a request is passed over.

## Not supported

Legacy providers, set up under `stt:` in YAML and without an entity.
