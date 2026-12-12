# The speak action

`entity_fallback.speak` says a message on media players, like `tts.speak`, and **fails when the message was not delivered**. A script can then react with `continue_on_error`, an automation shows the error in its trace, and a voice assistant that calls it as a tool is told that it did not work.

It works with any text-to-speech entity, a chain or not.

```yaml
action: entity_fallback.speak
data:
  entity_id: tts.my_chain
  media_player_entity_id:
    - media_player.kitchen
    - media_player.office
  message: "La cena está lista"
  language: es-ES
```

## What it checks

1. **Audio was produced.** The action waits for the first audio before it involves any speaker. If the engine produces none (for a chain: if every engine fails), the action fails and no speaker is asked to play anything.
2. **Every speaker accepted the request.** A media player that raises an error is reported with its error.
3. **Every speaker fetched the audio.** Each speaker gets an address of its own for the same audio, served by this integration. The action waits until each one has been sent the start of the audio.

It does not wait for the whole message: speakers start playing while a long message is still being produced, as with `tts.speak`.

## Fields

| Field | Default | What it does |
| :--- | :--- | :--- |
| `entity_id` | required | The text-to-speech entity that speaks. |
| `media_player_entity_id` | required | The media players to speak on. |
| `message` | required | The text. |
| `language` | the engine's | The language to speak in. |
| `options` | none | Options for the engine, such as `voice`. |
| `cache` | `true` | Keep the audio, so the same message is not made again. |
| `require` | `all` | `all`: fail unless every media player fetched the audio. `any`: one is enough. |
| `fetch_timeout` | `10` | Seconds the media players get to fetch the audio. |
| `pre_announce` | not sent | `true` or `false`: whether Music Assistant plays its chime before the message. Other media players ignore it. |

## What it returns

Called with a response variable, it returns each media player's outcome:

```yaml
players:
  media_player.kitchen: delivered
  media_player.office: not_fetched
delivered:
  - media_player.kitchen
missing:
  - media_player.office
```

| Outcome | Meaning |
| :--- | :--- |
| `delivered` | The start of the audio was sent to whoever fetched this media player's address. |
| `not_fetched` | Nobody fetched it within `fetch_timeout`. |
| `rejected` | The media player raised an error when asked to play. |

With `require: all` a response always has every media player as `delivered`; anything else is an error that names the media players and the reason. With `require: any` the response can list missing ones.

## What it cannot know

- **Whether sound came out.** A muted speaker, or one that fetched the audio and could not decode it, counts as delivered.
- **Who fetched.** Some integrations fetch on behalf of their players (a music server, a cast proxy). The fetch then proves that the server got the audio for that player, not that the player itself did.
- **A failure after the first audio.** If the engine breaks off in the middle of a message, the speakers hear the beginning and the action has already succeeded.

## Differences from `tts.speak`

- Each media player is asked separately, so players of one group may start a moment apart.
- The address a speaker is given is signed by Home Assistant and is longer than the one `tts.speak` hands out. A device that cannot handle long addresses will not fetch it, and the action reports it as `not_fetched`.
- An address stops working five minutes after the action ran.
- Music Assistant plays its pre-announcement chime by itself only for `tts.speak` addresses. Here it plays none unless `pre_announce: true` is given; that turns the chime on whatever the player's own chime setting says.
