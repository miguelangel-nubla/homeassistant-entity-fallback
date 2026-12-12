"""The speak action, with fake engines and fake speakers that fetch over HTTP."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from homeassistant.components import media_source
from homeassistant.components.media_player import (
    DATA_COMPONENT as MEDIA_PLAYERS,
)
from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from test_entity_fallback import DOMAIN, FakeStreamingTTS, FakeTTS, _setup

CHAIN = "tts.tts_voice_fallback"


class FakeSpeaker(MediaPlayerEntity):
    """A speaker that fetches what it is told to play, or does not."""

    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
    )

    def __init__(self, name: str, client, mode: str = "ok") -> None:
        self._attr_name = name
        self.client = client
        self.mode = mode
        self.urls: list[str] = []
        self.heard: list[bytes] = []
        self.statuses: list[int] = []
        self.extras: list[dict | None] = []

    async def async_play_media(self, media_type, media_id, **kwargs) -> None:
        self.extras.append(kwargs.get("extra"))
        if self.mode == "reject":
            raise HomeAssistantError("speaker is offline")
        # As media player integrations do: resolve the media source to a URL.
        item = await media_source.async_resolve_media(
            self.hass, media_id, self.entity_id
        )
        self.urls.append(item.url)
        if self.mode == "deaf":
            return
        self.hass.async_create_background_task(self._fetch(item.url), "fake speaker")

    async def _fetch(self, url: str) -> None:
        if self.mode == "late":
            await asyncio.sleep(1)
        if self.mode == "probes":
            await self.client.head(url)
        response = await self.client.get(url)
        self.statuses.append(response.status)
        self.heard.append(await response.read())


@pytest.fixture
async def house(hass: HomeAssistant, hass_client):
    """Return a function that sets up a chain over engines, and speakers by mode."""

    async def build(engines: list, **speakers: str) -> dict[str, FakeSpeaker]:
        await _setup(hass, "tts", engines)
        client = await hass_client()
        made = {
            name: FakeSpeaker(name, client, mode) for name, mode in speakers.items()
        }
        await hass.data[MEDIA_PLAYERS].async_add_entities(made.values())
        return made

    return build


async def speak(hass: HomeAssistant, *players: str, **data) -> dict:
    return await hass.services.async_call(
        DOMAIN,
        "speak",
        {
            "entity_id": CHAIN,
            "media_player_entity_id": [f"media_player.{p}" for p in players],
            "message": "hola",
            "cache": False,
            "fetch_timeout": 0.5,
            **data,
        },
        blocking=True,
        return_response=True,
    )


async def test_announcement_reaches_every_speaker(hass: HomeAssistant, house) -> None:
    speakers = await house([FakeTTS("primary")], kitchen="ok", office="ok")

    result = await speak(hass, "kitchen", "office")
    await hass.async_block_till_done()

    assert result == {
        "players": {
            "media_player.kitchen": "delivered",
            "media_player.office": "delivered",
        },
        "delivered": ["media_player.kitchen", "media_player.office"],
        "missing": [],
    }
    # Each speaker has a URL of its own and gets the audio from its start.
    assert speakers["kitchen"].urls != speakers["office"].urls
    assert speakers["kitchen"].heard == [b"primary:hola"]
    assert speakers["office"].heard == [b"primary:hola"]


async def test_no_pre_announce_sends_no_extra_data(hass: HomeAssistant, house) -> None:
    speakers = await house([FakeTTS("primary")], kitchen="ok")

    await speak(hass, "kitchen")

    # Home Assistant fills in an empty extra when none is given.
    assert speakers["kitchen"].extras == [{}]


@pytest.mark.parametrize("wanted", [True, False])
async def test_pre_announce_reaches_every_speaker(
    hass: HomeAssistant, house, wanted: bool
) -> None:
    """Music Assistant reads the chime choice from the play request's extra data."""
    speakers = await house([FakeTTS("primary")], kitchen="ok", office="ok")

    await speak(hass, "kitchen", "office", pre_announce=wanted)

    assert speakers["kitchen"].extras == [{"use_pre_announce": wanted}]
    assert speakers["office"].extras == [{"use_pre_announce": wanted}]


async def test_no_engine_speaking_is_an_error_and_no_speaker_is_bothered(
    hass: HomeAssistant, house
) -> None:
    speakers = await house(
        [FakeTTS("primary", "fail"), FakeTTS("backup", "empty")], kitchen="ok"
    )

    with pytest.raises(HomeAssistantError, match="No TTS engine"):
        await speak(hass, "kitchen")

    assert speakers["kitchen"].urls == []


async def test_a_fallback_engine_speaking_is_a_delivery(
    hass: HomeAssistant, house
) -> None:
    speakers = await house(
        [FakeTTS("primary", "fail"), FakeTTS("backup")], kitchen="ok"
    )

    result = await speak(hass, "kitchen")
    await hass.async_block_till_done()

    assert result["delivered"] == ["media_player.kitchen"]
    assert speakers["kitchen"].heard == [b"backup:hola"]


async def test_a_speaker_that_never_fetches_is_an_error(
    hass: HomeAssistant, house
) -> None:
    await house([FakeTTS("primary")], kitchen="ok", office="deaf")

    with pytest.raises(
        HomeAssistantError, match=r"media_player\.office \(did not fetch"
    ):
        await speak(hass, "kitchen", "office")


async def test_a_speaker_that_fetches_too_late_is_an_error(
    hass: HomeAssistant, house
) -> None:
    await house([FakeTTS("primary")], kitchen="late")

    with pytest.raises(HomeAssistantError, match="did not fetch"):
        await speak(hass, "kitchen")
    await asyncio.sleep(0.6)
    await hass.async_block_till_done()


async def test_any_speaker_is_enough_when_asked_so(hass: HomeAssistant, house) -> None:
    await house([FakeTTS("primary")], kitchen="ok", office="deaf", garage="reject")

    result = await speak(hass, "kitchen", "office", "garage", require="any")

    assert result["players"] == {
        "media_player.kitchen": "delivered",
        "media_player.office": "not_fetched",
        "media_player.garage": "rejected",
    }
    assert result["delivered"] == ["media_player.kitchen"]
    assert result["missing"] == ["media_player.office", "media_player.garage"]


async def test_no_speaker_at_all_is_an_error_even_when_any_is_enough(
    hass: HomeAssistant, house
) -> None:
    await house([FakeTTS("primary")], office="deaf", garage="reject")

    with pytest.raises(HomeAssistantError) as err:
        await speak(hass, "office", "garage", require="any")

    assert "media_player.office (did not fetch the audio)" in str(err.value)
    assert "media_player.garage (speaker is offline)" in str(err.value)


async def test_a_speaker_that_refuses_does_not_keep_the_others_waiting(
    hass: HomeAssistant, house
) -> None:
    speakers = await house([FakeTTS("primary")], kitchen="ok", garage="reject")

    with pytest.raises(
        HomeAssistantError, match=r"media_player\.garage \(speaker is offline\)"
    ):
        await speak(hass, "kitchen", "garage")
    await hass.async_block_till_done()

    assert speakers["kitchen"].heard == [b"primary:hola"]


async def test_a_speaker_that_probes_before_fetching_counts_once(
    hass: HomeAssistant, house
) -> None:
    speakers = await house([FakeTTS("primary")], kitchen="probes")

    result = await speak(hass, "kitchen")
    await hass.async_block_till_done()

    assert result["delivered"] == ["media_player.kitchen"]
    assert speakers["kitchen"].heard == [b"primary:hola"]


async def test_returns_at_the_first_audio_of_a_long_answer(
    hass: HomeAssistant, house
) -> None:
    """The speakers get the start right away and the rest as it is produced."""
    engine = FakeStreamingTTS("primary")
    speakers = await house([engine], kitchen="ok")

    result = await speak(hass, "kitchen", message="uno dos tres")
    await hass.async_block_till_done()

    assert result["delivered"] == ["media_player.kitchen"]
    assert speakers["kitchen"].heard == [b"primary:uno dos tres|"]


async def test_works_with_an_engine_that_is_not_a_chain(
    hass: HomeAssistant, house
) -> None:
    speakers = await house([FakeTTS("primary"), FakeTTS("backup")], kitchen="ok")

    result = await speak(hass, "kitchen", entity_id="tts.backup")
    await hass.async_block_till_done()

    assert result["delivered"] == ["media_player.kitchen"]
    assert speakers["kitchen"].heard == [b"backup:hola"]


@pytest.mark.parametrize(
    "data",
    [{"entity_id": "tts.nobody"}, {"language": "xx_XX"}],
)
async def test_what_the_engine_cannot_do_is_an_error(
    hass: HomeAssistant, house, data
) -> None:
    speakers = await house([FakeTTS("primary")], kitchen="ok")

    with pytest.raises(HomeAssistantError):
        await speak(hass, "kitchen", **data)

    assert speakers["kitchen"].urls == []


async def test_a_speaker_url_stops_working_after_a_while(
    hass: HomeAssistant, house, hass_client, freezer
) -> None:
    speakers = await house([FakeTTS("primary")], kitchen="ok")
    await speak(hass, "kitchen")
    await hass.async_block_till_done()
    client = await hass_client()
    [url] = speakers["kitchen"].urls
    assert (await client.get(url)).status == 200

    freezer.tick(timedelta(minutes=6))

    assert (await client.get(url)).status == 404
    assert (await client.head(url)).status == 404
    assert (await client.get("/api/entity_fallback/speech/made-up.mp3")).status == 404
