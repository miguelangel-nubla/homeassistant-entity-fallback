"""Failover between fake TTS and STT engines, in a real Home Assistant core."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from homeassistant.components import conversation, stt, tts
from homeassistant.components.tts import TTSAudioRequest, TTSAudioResponse
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent, llm
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)

DOMAIN = "entity_fallback"


class FakeTTS(tts.TextToSpeechEntity):
    """A TTS engine that answers, fails, returns nothing or hangs."""

    _attr_supported_languages = ["es_ES", "en_US"]
    _attr_default_language = "es_ES"
    _attr_supported_options = [tts.ATTR_VOICE, tts.ATTR_PREFERRED_FORMAT]

    def __init__(
        self,
        name: str,
        mode: str = "ok",
        languages: list[str] | None = None,
        delay: float = 0,
    ) -> None:
        self._attr_name = name
        self.mode = mode
        self.delay = delay
        self.calls: list[tuple[str, str, dict]] = []
        if languages:
            self._attr_supported_languages = languages
            self._attr_default_language = languages[0]

    async def async_get_tts_audio(self, message, language, options):
        self.calls.append((message, language, options))
        await asyncio.sleep(self.delay)
        if self.mode == "fail":
            raise HomeAssistantError("boom")
        if self.mode == "empty":
            return None, None
        if self.mode == "hang":
            await asyncio.Event().wait()
        return "mp3", f"{self.name}:{message}".encode()


class FakeStreamingTTS(FakeTTS):
    """A TTS engine that takes its text as a stream."""

    async def async_stream_tts_audio(
        self, request: TTSAudioRequest
    ) -> TTSAudioResponse:
        self.calls.append(("<stream>", request.language, request.options))
        if self.mode == "fail":
            raise HomeAssistantError("boom")

        async def audio() -> AsyncGenerator[bytes]:
            async for text in request.message_gen:
                if self.mode == "hang":
                    await asyncio.Event().wait()
                if self.mode == "midstream" and text == "dos":
                    raise HomeAssistantError("lost connection")
                yield f"{self.name}:{text}|".encode()

        return TTSAudioResponse("mp3", audio())


class FakeSTT(stt.SpeechToTextEntity):
    """An STT engine that answers, fails, errors or hangs."""

    supported_formats = [stt.AudioFormats.WAV]
    supported_codecs = [stt.AudioCodecs.PCM]
    supported_bit_rates = [stt.AudioBitRates.BITRATE_16]
    supported_sample_rates = [stt.AudioSampleRates.SAMPLERATE_16000]
    supported_channels = [stt.AudioChannels.CHANNEL_MONO]

    def __init__(
        self,
        name: str,
        mode: str = "ok",
        languages: list[str] | None = None,
        text: str | None = None,
        delay: float = 0,
    ) -> None:
        self._attr_name = name
        self.mode = mode
        self.delay = delay
        self._languages = languages or ["es"]
        self.text = text
        self.heard: list[tuple[str, bytes]] = []

    @property
    def supported_languages(self) -> list[str]:
        return self._languages

    async def async_process_audio_stream(self, metadata, stream):
        if self.mode == "fail_early":
            raise HomeAssistantError("connection refused")
        audio = b"".join([chunk async for chunk in stream])
        self.heard.append((metadata.language, audio))
        await asyncio.sleep(self.delay)
        if self.mode == "fail":
            raise HomeAssistantError("boom")
        if self.mode == "error":
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        if self.mode == "hang":
            await asyncio.Event().wait()
        text = self.name if self.text is None else self.text
        return stt.SpeechResult(text, stt.SpeechResultState.SUCCESS)


class FakeAgent(conversation.ConversationEntity):
    """A conversation agent that answers, fails early or late, errors or hangs."""

    _attr_supports_streaming = True

    def __init__(self, name: str, mode: str = "ok", languages=None) -> None:
        self._attr_name = name
        self.mode = mode
        self._languages = languages or "*"
        self.asked: list[tuple[str, str, list[str]]] = []
        self.prepared: list[str | None] = []
        self.release = asyncio.Event()

    async def async_prepare(self, language=None) -> None:
        self.prepared.append(language)

    @property
    def supported_languages(self):
        return self._languages

    async def _async_handle_message(self, user_input, chat_log):
        # What it was asked, in which language, and what it could read before.
        seen = [f"{c.role}:{c.content}" for c in chat_log.content[1:]]
        self.asked.append((user_input.text, user_input.language, seen))
        response = intent.IntentResponse(language=user_input.language)
        if self.mode == "fail":
            raise HomeAssistantError("connection refused")
        if self.mode == "error":
            response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, "no API")
            return conversation.ConversationResult(response, chat_log.conversation_id)
        if self.mode == "no_match":
            response.async_set_error(
                intent.IntentResponseErrorCode.NO_INTENT_MATCH, "no entiendo"
            )
            return conversation.ConversationResult(response, chat_log.conversation_id)
        if self.mode == "hang":
            await asyncio.Event().wait()
        if self.mode == "stubborn":
            # Ignores being cancelled, as code stuck in a thread would.
            while not self.release.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    await self.release.wait()
        if self.mode == "thinks_then_fails":
            # Signs of life, but nothing said or done.
            async def thinking():
                yield {"role": "assistant"}
                yield {"thinking_content": "hmm"}

            async for _ in chat_log.async_add_delta_content_stream(
                self.entity_id, thinking()
            ):
                pass
            raise HomeAssistantError("lost connection")
        if self.mode == "tool_then_fails":
            chat_log.async_add_assistant_content_without_tools(
                conversation.ToolResultContent(
                    agent_id=self.entity_id,
                    tool_call_id="1",
                    tool_name="HassTurnOn",
                    result=llm.ToolResult(data={}),
                )
            )
            raise HomeAssistantError("lost connection")

        async def answer():
            yield {"role": "assistant"}
            if self.mode == "slow":
                await asyncio.sleep(0.5)
            yield {"content": f"{self.name}: "}
            if self.mode == "speaks_then_fails":
                raise HomeAssistantError("lost connection")
            yield {"content": user_input.text}

        async for _ in chat_log.async_add_delta_content_stream(
            self.entity_id, answer()
        ):
            pass
        response.async_set_speech(chat_log.content[-1].content)
        return conversation.ConversationResult(response, chat_log.conversation_id)


_COMPONENTS = {
    "tts": tts.DATA_COMPONENT,
    "stt": stt.DATA_COMPONENT,
    "conversation": conversation.DATA_COMPONENT,
}


async def _ask(
    hass: HomeAssistant, text: str, language: str = "es", conversation_id=None
):
    """Ask the conversation chain; return its result."""
    return await conversation.async_converse(
        hass,
        text,
        conversation_id,
        Context(),
        language=language,
        agent_id="conversation.conversation_voice_fallback",
    )


def _said(result) -> str:
    return result.response.speech["plain"]["speech"]


async def _setup(
    hass: HomeAssistant, kind: str, engines: list, **options
) -> MockConfigEntry:
    """Add fake engines and a chain over them, in the order given."""
    # The conversation component reads which entities are exposed to it.
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, kind, {})
    component = hass.data[_COMPONENTS[kind]]
    await component.async_add_entities(engines)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"{kind.upper()} voice fallback",
        data={"kind": kind},
        options={"engines": [e.entity_id for e in engines], "timeout": 0.2, **options},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _speak(
    hass: HomeAssistant, message, *, language=None, options=None, cache=False
) -> bytes:
    """Fetch audio the way a speaker does: create the stream, then read it."""
    stream = hass.data[tts.DATA_TTS_MANAGER].async_create_result_stream(
        "tts.tts_voice_fallback",
        use_file_cache=cache,
        language=language,
        options=options,
    )
    if isinstance(message, str):
        stream.async_set_message(message)
    else:
        stream.async_set_message_stream(message)
    return b"".join([chunk async for chunk in stream.async_stream_result()])


def _metadata(language: str = "es") -> stt.SpeechMetadata:
    return stt.SpeechMetadata(
        language=language,
        format=stt.AudioFormats.WAV,
        codec=stt.AudioCodecs.PCM,
        bit_rate=stt.AudioBitRates.BITRATE_16,
        sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
        channel=stt.AudioChannels.CHANNEL_MONO,
    )


async def _audio(*chunks: bytes, gap: float = 0) -> AsyncGenerator[bytes]:
    for chunk in chunks:
        yield chunk
        await asyncio.sleep(gap)


async def _listen(
    hass: HomeAssistant, *chunks: bytes, language: str = "es", gap: float = 0
) -> stt.SpeechResult:
    entity = stt.async_get_speech_to_text_entity(hass, "stt.stt_voice_fallback")
    return await entity.internal_async_process_audio_stream(
        _metadata(language), _audio(*chunks, gap=gap)
    )


def _problem(hass: HomeAssistant, kind: str) -> str:
    return hass.states.get(f"binary_sensor.{kind}_voice_fallback_problem").state


def _served_by(hass: HomeAssistant, kind: str):
    return hass.states.get(f"sensor.{kind}_voice_fallback_served_by")


# --- TTS -------------------------------------------------------------------


async def test_tts_healthy_primary_serves(hass: HomeAssistant) -> None:
    primary, backup = FakeTTS("primary"), FakeTTS("backup")
    await _setup(hass, "tts", [primary, backup])

    assert await _speak(hass, "hola", options={"voice": "davefx"}) == b"primary:hola"

    assert primary.calls == [("hola", "es_ES", {"voice": "davefx"})]
    assert backup.calls == []
    assert _problem(hass, "tts") == "off"
    assert _served_by(hass, "tts").state == "tts.primary"


@pytest.mark.parametrize("mode", ["fail", "empty", "hang"])
async def test_tts_falls_back_when_primary_gives_no_audio(
    hass: HomeAssistant, mode: str
) -> None:
    primary, backup = FakeTTS("primary", mode), FakeTTS("backup")
    await _setup(hass, "tts", [primary, backup])

    assert await _speak(hass, "hola") == b"backup:hola"

    assert _problem(hass, "tts") == "on"
    served = _served_by(hass, "tts")
    assert served.state == "tts.backup"
    assert served.attributes["fallback_count"] == 1
    assert served.attributes["engines"][0]["skipped"] is True
    assert served.attributes["engines"][0]["error"]


async def test_tts_fallback_gets_its_own_language_and_options(
    hass: HomeAssistant,
) -> None:
    """The primary's voice means nothing to another engine."""
    primary, backup = (
        FakeTTS("primary", "fail"),
        FakeTTS("backup", languages=["es", "en"]),
    )
    await _setup(
        hass,
        "tts",
        [primary, backup],
        overrides={"tts.backup": {"language": "es", "options": {"voice": "google"}}},
    )

    await _speak(hass, "hola", language="es_ES", options={"voice": "davefx"})

    assert backup.calls == [("hola", "es", {"voice": "google"})]


async def test_tts_fallback_language_is_matched_without_override(
    hass: HomeAssistant,
) -> None:
    primary, backup = (
        FakeTTS("primary", "fail"),
        FakeTTS("backup", languages=["en", "es"]),
    )
    await _setup(hass, "tts", [primary, backup])

    await _speak(hass, "hola", language="es_ES")

    assert backup.calls[0][1] == "es"


async def test_tts_breaker_skips_failed_primary_then_retries(
    hass: HomeAssistant,
) -> None:
    primary, backup = FakeTTS("primary", "hang"), FakeTTS("backup")
    entry = await _setup(hass, "tts", [primary, backup], cooldown=300)

    await _speak(hass, "uno")
    await _speak(hass, "dos")
    assert len(primary.calls) == 1, "second request must not wait for the primary again"
    assert _problem(hass, "tts") == "on"

    # Cooldown over and the primary is back.
    entry.runtime_data._skip_until.clear()
    primary.mode = "ok"
    assert await _speak(hass, "tres") == b"primary:tres"
    assert _problem(hass, "tts") == "off"
    assert _served_by(hass, "tts").state == "tts.primary"


async def test_sensors_show_the_end_of_a_skip_without_a_request(
    hass: HomeAssistant,
) -> None:
    """The served-by sensor must not keep saying "skipped" after the cooldown."""
    primary, backup = FakeTTS("primary", "fail"), FakeTTS("backup")
    await _setup(hass, "tts", [primary, backup], cooldown=0.2)

    await _speak(hass, "uno")
    assert _served_by(hass, "tts").attributes["engines"][0]["skipped"] is True

    await asyncio.sleep(0.4)
    await hass.async_block_till_done()
    engine = _served_by(hass, "tts").attributes["engines"][0]
    assert engine["skipped"] is False
    # Still the primary's last word: it has not served a request since.
    assert engine["error"]
    assert _problem(hass, "tts") == "on"


async def test_tts_skipped_engine_is_last_resort(hass: HomeAssistant) -> None:
    primary, backup = FakeTTS("primary", "fail"), FakeTTS("backup")
    await _setup(hass, "tts", [primary, backup])
    await _speak(hass, "uno")

    primary.mode, backup.mode = "ok", "fail"
    assert await _speak(hass, "dos") == b"primary:dos"


async def test_tts_all_engines_failing_is_an_error(hass: HomeAssistant) -> None:
    await _setup(hass, "tts", [FakeTTS("primary", "fail"), FakeTTS("backup", "empty")])

    with pytest.raises(HomeAssistantError, match="No TTS engine"):
        await _speak(hass, "hola")
    assert _problem(hass, "tts") == "on"


async def test_tts_missing_engine_falls_back(hass: HomeAssistant) -> None:
    backup = FakeTTS("backup")
    assert await async_setup_component(hass, "tts", {})
    await hass.data[tts.DATA_COMPONENT].async_add_entities([backup])
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="TTS voice fallback",
        data={"kind": "tts"},
        options={"engines": ["tts.gone", "tts.backup"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert await _speak(hass, "hola", language="es_ES") == b"backup:hola"


async def test_tts_keeps_primary_languages_when_its_entity_is_gone(
    hass: HomeAssistant,
) -> None:
    """Callers keep sending the primary's language codes (server off at startup)."""
    primary = FakeTTS("primary", languages=["es-ES"])
    backup = FakeTTS("backup", languages=["en_US", "es_ES"])
    entry = await _setup(hass, "tts", [primary, backup])
    assert await _speak(hass, "uno", language="es-ES") == b"primary:uno"

    await primary.async_remove()
    assert (
        await _speak(hass, "dos", language="es-ES", options={"voice": "monica"})
        == b"backup:dos"
    )
    assert backup.calls == [("dos", "es_ES", {})]

    # The same after the chain itself restarts without the primary.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert await _speak(hass, "tres", language="es-ES") == b"backup:tres"


async def test_tts_streamed_text_is_replayed_to_the_fallback(
    hass: HomeAssistant,
) -> None:
    """An LLM answer arrives as a stream that can only be read once."""
    primary, backup = FakeStreamingTTS("primary", "hang"), FakeStreamingTTS("backup")
    await _setup(hass, "tts", [primary, backup])

    async def answer() -> AsyncGenerator[str]:
        for word in ("uno", "dos", "tres"):
            yield word
            await asyncio.sleep(0.05)

    assert await _speak(hass, answer()) == b"backup:uno|backup:dos|backup:tres|"


async def test_tts_slow_text_is_not_held_against_the_engine(
    hass: HomeAssistant,
) -> None:
    """The timeout counts from the last text given (here an LLM slow to start)."""
    primary, backup = FakeStreamingTTS("primary"), FakeStreamingTTS("backup")
    await _setup(hass, "tts", [primary, backup], timeout=0.2)

    async def slow_answer() -> AsyncGenerator[str]:
        await asyncio.sleep(0.5)
        yield "uno"

    assert await _speak(hass, slow_answer()) == b"primary:uno|"
    assert _problem(hass, "tts") == "off"


async def test_tts_fallback_gets_its_own_timeout(hass: HomeAssistant) -> None:
    """Time a hung primary used up is not taken from the fallback after it."""
    primary, backup = FakeTTS("primary", "hang"), FakeTTS("backup", delay=0.15)
    await _setup(hass, "tts", [primary, backup], timeout=0.2)

    assert await _speak(hass, "hola") == b"backup:hola"


async def test_tts_each_engine_gets_the_whole_timeout(
    hass: HomeAssistant,
) -> None:
    """A primary that is slow to fail leaves the next engine its full timeout.

    The text is complete before any engine starts, so the clock cannot restart
    on new text: it has to restart for each engine.
    """
    primary = FakeTTS("primary", "fail", delay=0.15)
    backup = FakeTTS("backup", delay=0.1)
    await _setup(hass, "tts", [primary, backup], timeout=0.2)

    assert await _speak(hass, "hola") == b"backup:hola"
    assert _problem(hass, "tts") == "on"


async def test_tts_mid_stream_failure_is_not_retried(hass: HomeAssistant) -> None:
    """Part of the answer was already heard; a second voice must not restart it."""
    primary, backup = (
        FakeStreamingTTS("primary", "midstream"),
        FakeStreamingTTS("backup"),
    )
    await _setup(hass, "tts", [primary, backup])

    async def answer() -> AsyncGenerator[str]:
        for word in ("uno", "dos"):
            yield word

    with pytest.raises(HomeAssistantError, match="lost connection"):
        await _speak(hass, answer())
    assert backup.calls == []
    assert _problem(hass, "tts") == "on"


async def test_tts_fallback_audio_is_not_kept_in_the_cache(
    hass: HomeAssistant, _tts_cache_dir
) -> None:
    """Otherwise the phrase keeps the fallback's voice after the primary is back."""
    primary, backup = FakeTTS("primary", "fail"), FakeTTS("backup")
    entry = await _setup(hass, "tts", [primary, backup])

    assert await _speak(hass, "hola", cache=True) == b"backup:hola"
    for _ in range(100):
        await asyncio.sleep(0.05)
        await hass.async_block_till_done()
        if not hass.data[tts.DATA_TTS_MANAGER].file_cache and not list(
            _tts_cache_dir.iterdir()
        ):
            break
    assert hass.data[tts.DATA_TTS_MANAGER].file_cache == {}
    assert list(_tts_cache_dir.iterdir()) == []

    entry.runtime_data._skip_until.clear()
    primary.mode = "ok"
    assert await _speak(hass, "hola", cache=True) == b"primary:hola"


async def test_tts_primary_audio_is_cached(hass: HomeAssistant, _tts_cache_dir) -> None:
    primary = FakeTTS("primary")
    await _setup(hass, "tts", [primary, FakeTTS("backup")])

    await _speak(hass, "hola", cache=True)
    for _ in range(100):  # the file is written by a background task
        if hass.data[tts.DATA_TTS_MANAGER].file_cache:
            break
        await asyncio.sleep(0.05)
    hass.data[tts.DATA_TTS_MANAGER].mem_cache.clear()
    await _speak(hass, "hola", cache=True)

    assert len(primary.calls) == 1
    assert len(list(_tts_cache_dir.iterdir())) == 1


async def test_tts_stands_in_for_the_primary(hass: HomeAssistant) -> None:
    await _setup(hass, "tts", [FakeTTS("primary"), FakeTTS("backup", languages=["en"])])
    entity = hass.data[tts.DATA_COMPONENT].get_entity("tts.tts_voice_fallback")

    assert entity.supported_languages == ["es_ES", "en_US"]
    assert entity.default_language == "es_ES"
    # Delivery options are left to Home Assistant so any engine can satisfy them.
    assert entity.supported_options == [tts.ATTR_VOICE]


# --- STT -------------------------------------------------------------------


async def test_stt_healthy_primary_serves(hass: HomeAssistant) -> None:
    primary, backup = FakeSTT("primary"), FakeSTT("backup")
    await _setup(hass, "stt", [primary, backup])

    result = await _listen(hass, b"ab", b"cd")

    assert result.text == "primary"
    assert primary.heard == [("es", b"abcd")]
    assert backup.heard == []
    assert _problem(hass, "stt") == "off"


@pytest.mark.parametrize("mode", ["fail", "error", "hang", "fail_early"])
async def test_stt_fallback_hears_the_whole_audio(
    hass: HomeAssistant, mode: str
) -> None:
    primary, backup = FakeSTT("primary", mode), FakeSTT("backup")
    await _setup(hass, "stt", [primary, backup])

    result = await _listen(hass, b"ab", b"cd", b"ef", gap=0.02)

    assert result.text == "backup"
    assert backup.heard == [("es", b"abcdef")]
    assert _problem(hass, "stt") == "on"
    assert _served_by(hass, "stt").state == "stt.backup"


async def test_stt_silence_is_not_a_failure(hass: HomeAssistant) -> None:
    primary, backup = FakeSTT("primary", text=""), FakeSTT("backup")
    await _setup(hass, "stt", [primary, backup])

    result = await _listen(hass, b"ab")

    assert result == stt.SpeechResult("", stt.SpeechResultState.SUCCESS)
    assert backup.heard == []
    assert _problem(hass, "stt") == "off"


async def test_stt_empty_passes_on_when_the_engine_is_set_to(
    hass: HomeAssistant,
) -> None:
    """A closed-vocabulary primary that heard nothing it knows is not a failure."""
    primary, backup = FakeSTT("primary", text=""), FakeSTT("backup")
    await _setup(
        hass,
        "stt",
        [primary, backup],
        overrides={"stt.primary": {"pass_on_empty": True}},
    )

    result = await _listen(hass, b"ab", b"cd", gap=0.02)

    assert result.text == "backup"
    assert backup.heard == [("es", b"abcd")]
    assert _problem(hass, "stt") == "off"
    assert _served_by(hass, "stt").state == "stt.backup"
    # Not skipped: the next request goes to the primary again.
    await _listen(hass, b"ef")
    assert len(primary.heard) == 2


async def test_stt_empty_everywhere_is_still_silence(hass: HomeAssistant) -> None:
    primary, backup = FakeSTT("primary", text=" "), FakeSTT("backup", text="")
    await _setup(
        hass,
        "stt",
        [primary, backup],
        overrides={"stt.primary": {"pass_on_empty": True}},
    )

    result = await _listen(hass, b"ab")

    assert result == stt.SpeechResult("", stt.SpeechResultState.SUCCESS)
    assert _served_by(hass, "stt").state == "stt.backup"


async def test_stt_empty_is_kept_when_the_next_engine_fails(
    hass: HomeAssistant,
) -> None:
    """The engine that passed is the answer, and is not blamed."""
    primary, backup = FakeSTT("primary", text=""), FakeSTT("backup", "fail")
    await _setup(
        hass,
        "stt",
        [primary, backup],
        overrides={"stt.primary": {"pass_on_empty": True}},
    )

    result = await _listen(hass, b"ab")

    assert result == stt.SpeechResult("", stt.SpeechResultState.SUCCESS)
    assert _problem(hass, "stt") == "off"
    assert _served_by(hass, "stt").state == "stt.primary"


async def test_stt_passing_on_empty_clears_an_earlier_failure(
    hass: HomeAssistant,
) -> None:
    primary, backup = FakeSTT("primary", "fail"), FakeSTT("backup")
    await _setup(
        hass,
        "stt",
        [primary, backup],
        cooldown=0,
        overrides={"stt.primary": {"pass_on_empty": True}},
    )
    await _listen(hass, b"ab")
    assert _problem(hass, "stt") == "on"

    primary.mode, primary.text = "ok", ""
    await _listen(hass, b"cd")

    assert _problem(hass, "stt") == "off"


async def test_stt_long_speech_is_not_held_against_the_engine(
    hass: HomeAssistant,
) -> None:
    """The timeout counts from the end of the audio."""
    primary, backup = FakeSTT("primary"), FakeSTT("backup")
    await _setup(hass, "stt", [primary, backup], timeout=0.2)

    result = await _listen(hass, *[b"x"] * 8, gap=0.1)

    assert result.text == "primary"


async def test_stt_each_engine_gets_the_whole_timeout(
    hass: HomeAssistant,
) -> None:
    """A primary that is slow to fail leaves the next engine its full timeout."""
    primary = FakeSTT("primary", "fail", delay=0.15)
    backup = FakeSTT("backup", delay=0.1)
    await _setup(hass, "stt", [primary, backup], timeout=0.2)

    result = await _listen(hass, b"x")

    assert result.text == "backup"
    assert _problem(hass, "stt") == "on"


async def test_stt_fallback_language_is_matched(hass: HomeAssistant) -> None:
    primary, backup = (
        FakeSTT("primary", "fail"),
        FakeSTT("backup", languages=["en-US", "es-ES"]),
    )
    await _setup(hass, "stt", [primary, backup])

    await _listen(hass, b"ab")

    assert backup.heard == [("es-ES", b"ab")]


async def test_stt_keeps_primary_languages_when_its_entity_is_gone(
    hass: HomeAssistant,
) -> None:
    primary, backup = (
        FakeSTT("primary", languages=["es-ES"]),
        FakeSTT("backup", languages=["es"]),
    )
    entry = await _setup(hass, "stt", [primary, backup])
    entity = stt.async_get_speech_to_text_entity(hass, "stt.stt_voice_fallback")
    assert entity.supported_languages == ["es-ES"]

    await primary.async_remove()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    entity = stt.async_get_speech_to_text_entity(hass, "stt.stt_voice_fallback")
    assert entity.supported_languages == ["es-ES"]
    assert (await _listen(hass, b"ab", language="es-ES")).text == "backup"
    assert backup.heard == [("es", b"ab")]


async def test_stt_breaker_skips_failed_primary(hass: HomeAssistant) -> None:
    primary, backup = FakeSTT("primary", "fail"), FakeSTT("backup")
    await _setup(hass, "stt", [primary, backup])

    await _listen(hass, b"ab")
    await _listen(hass, b"cd")

    assert len(primary.heard) == 1


async def test_stt_all_engines_failing_is_an_error(hass: HomeAssistant) -> None:
    await _setup(hass, "stt", [FakeSTT("primary", "fail"), FakeSTT("backup", "error")])

    result = await _listen(hass, b"ab")

    assert result == stt.SpeechResult(None, stt.SpeechResultState.ERROR)


# --- Conversation ----------------------------------------------------------


async def test_conversation_healthy_primary_answers(hass: HomeAssistant) -> None:
    primary, backup = FakeAgent("primary"), FakeAgent("backup")
    await _setup(hass, "conversation", [primary, backup])

    result = await _ask(hass, "hola")
    assert _said(result) == "primary: hola"
    assert backup.asked == []
    assert (
        hass.states.get("sensor.conversation_voice_fallback_served_by").state
        == "conversation.primary"
    )
    assert (
        hass.states.get("binary_sensor.conversation_voice_fallback_problem").state
        == "off"
    )


@pytest.mark.parametrize("mode", ["fail", "error", "hang", "thinks_then_fails"])
async def test_conversation_falls_back_while_nothing_was_said_or_done(
    hass: HomeAssistant, mode: str
) -> None:
    primary, backup = FakeAgent("primary", mode), FakeAgent("backup")
    await _setup(hass, "conversation", [primary, backup])

    result = await _ask(hass, "hola")
    assert _said(result) == "backup: hola"
    # The backup reads the question once and nothing from the failed agent.
    assert backup.asked == [("hola", "es", ["user:hola"])]
    assert (
        hass.states.get("binary_sensor.conversation_voice_fallback_problem").state
        == "on"
    )

    # The breaker is open: the next question goes straight to the backup.
    await _ask(hass, "adios")
    assert len(primary.asked) == 1


@pytest.mark.parametrize("mode", ["speaks_then_fails", "tool_then_fails"])
async def test_conversation_does_not_repeat_what_an_agent_started(
    hass: HomeAssistant, mode: str
) -> None:
    primary, backup = FakeAgent("primary", mode), FakeAgent("backup")
    await _setup(hass, "conversation", [primary, backup])

    result = await _ask(hass, "enciende la luz")
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert _said(result) == "lost connection"
    assert backup.asked == []
    # It still trips the breaker, so the next request is not lost too.
    assert (
        hass.states.get("binary_sensor.conversation_voice_fallback_problem").state
        == "on"
    )
    assert _said(await _ask(hass, "hola")) == "backup: hola"


async def test_conversation_an_answer_that_is_an_error_is_still_an_answer(
    hass: HomeAssistant,
) -> None:
    primary, backup = FakeAgent("primary", "no_match"), FakeAgent("backup")
    await _setup(hass, "conversation", [primary, backup])

    assert _said(await _ask(hass, "hola")) == "no entiendo"
    assert backup.asked == []
    assert (
        hass.states.get("binary_sensor.conversation_voice_fallback_problem").state
        == "off"
    )


async def test_conversation_slow_answer_is_not_held_against_the_agent(
    hass: HomeAssistant,
) -> None:
    primary, backup = FakeAgent("primary", "slow"), FakeAgent("backup")
    await _setup(hass, "conversation", [primary, backup])

    # Longer than the 0.2 s timeout, but it showed a sign of life in time.
    assert _said(await _ask(hass, "hola")) == "primary: hola"


async def test_conversation_all_agents_failing_gives_the_last_error(
    hass: HomeAssistant,
) -> None:
    await _setup(
        hass,
        "conversation",
        [FakeAgent("primary", "fail"), FakeAgent("backup", "error")],
    )

    result = await _ask(hass, "hola")
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert _said(result) == "no API"


async def test_conversation_silent_agents_give_a_sentence_fit_to_be_spoken(
    hass: HomeAssistant,
) -> None:
    await _setup(
        hass,
        "conversation",
        [FakeAgent("primary", "hang"), FakeAgent("backup", "hang")],
    )

    assert _said(await _ask(hass, "hola")) == "None of the conversation agents answered"


async def test_conversation_continues_with_the_history(hass: HomeAssistant) -> None:
    primary, backup = FakeAgent("primary"), FakeAgent("backup")
    await _setup(hass, "conversation", [primary, backup])

    first = await _ask(hass, "uno")
    primary.mode = "fail"
    second = await _ask(hass, "dos", conversation_id=first.conversation_id)
    assert second.conversation_id == first.conversation_id
    assert backup.asked[-1][2] == ["user:uno", "assistant:primary: uno", "user:dos"]


async def test_conversation_stands_in_for_the_primary(hass: HomeAssistant) -> None:
    primary = FakeAgent("primary", languages=["es", "en"])
    backup = FakeAgent("backup", languages=["es-ES"])
    backup._attr_supports_streaming = False
    await _setup(hass, "conversation", [primary, backup])
    chain = hass.data[conversation.DATA_COMPONENT].get_entity(
        "conversation.conversation_voice_fallback"
    )

    assert chain.supported_languages == ["es", "en"]
    assert chain.supports_streaming is True
    info = conversation.async_get_agent_info(hass, chain.entity_id)
    assert info.name == "CONVERSATION voice fallback"

    # A fallback is asked in the closest language it has.
    primary.mode = "fail"
    await _ask(hass, "hola")
    assert backup.asked[-1][1] == "es-ES"

    # Remembered while the primary's entity does not exist.
    await hass.data[conversation.DATA_COMPONENT].async_remove_entity(
        "conversation.primary"
    )
    assert chain.supported_languages == ["es", "en"]
    assert chain.supports_streaming is True


# --- Things that are not the engines' fault -------------------------------


async def test_tts_text_that_breaks_off_is_not_held_against_the_engines(
    hass: HomeAssistant,
) -> None:
    primary, backup = FakeStreamingTTS("primary"), FakeTTS("backup")
    await _setup(hass, "tts", [primary, backup])
    entity = hass.data[tts.DATA_COMPONENT].get_entity("tts.tts_voice_fallback")

    async def broken_text() -> AsyncGenerator[str]:
        raise HomeAssistantError("the language model went away")
        yield

    with pytest.raises(HomeAssistantError, match="broke off"):
        await entity.async_stream_tts_audio(TTSAudioRequest("es_ES", {}, broken_text()))

    assert backup.calls == []
    assert _problem(hass, "tts") == "off"
    assert await _speak(hass, "hola") == b"primary:hola|"


async def test_stt_audio_that_breaks_off_is_not_held_against_the_engines(
    hass: HomeAssistant,
) -> None:
    primary, backup = FakeSTT("primary"), FakeSTT("backup")
    await _setup(hass, "stt", [primary, backup])
    entity = stt.async_get_speech_to_text_entity(hass, "stt.stt_voice_fallback")

    async def broken_audio() -> AsyncGenerator[bytes]:
        yield b"ho"
        raise HomeAssistantError("the microphone went away")

    result = await entity.internal_async_process_audio_stream(
        _metadata(), broken_audio()
    )
    assert result.result is stt.SpeechResultState.ERROR
    assert backup.heard == []
    assert _problem(hass, "stt") == "off"
    assert (await _listen(hass, b"hola")).text == "primary"


async def test_an_outage_is_logged_once_and_its_end_too(
    hass: HomeAssistant, caplog
) -> None:
    primary, backup = FakeTTS("primary", "fail"), FakeTTS("backup")
    await _setup(hass, "tts", [primary, backup], cooldown=0.05)
    caplog.set_level("INFO")

    for phrase in ("uno", "dos", "tres"):
        assert await _speak(hass, phrase) == f"backup:{phrase}".encode()
        await asyncio.sleep(0.1)
    assert len(primary.calls) == 3
    warnings = [
        r
        for r in caplog.records
        if r.levelname == "WARNING" and "tts.primary failed" in r.message
    ]
    assert len(warnings) == 1

    primary.mode = "ok"
    assert await _speak(hass, "cuatro") == b"primary:cuatro"
    assert "tts.primary is working again" in caplog.text


async def test_tts_can_be_asked_for_a_whole_message_directly(
    hass: HomeAssistant,
) -> None:
    await _setup(hass, "tts", [FakeTTS("primary", "fail"), FakeTTS("backup")])
    entity = hass.data[tts.DATA_COMPONENT].get_entity("tts.tts_voice_fallback")

    assert await entity.async_get_tts_audio("hola", "es_ES", {}) == (
        "mp3",
        b"backup:hola",
    )


async def test_stt_engines_with_no_format_in_common(hass: HomeAssistant) -> None:
    primary, odd = FakeSTT("primary"), FakeSTT("odd")
    odd.supported_sample_rates = [stt.AudioSampleRates.SAMPLERATE_8000]
    await _setup(hass, "stt", [primary, odd])
    entity = stt.async_get_speech_to_text_entity(hass, "stt.stt_voice_fallback")

    # The chain offers what the primary accepts, not nothing.
    assert entity.supported_sample_rates == [stt.AudioSampleRates.SAMPLERATE_16000]
    assert entity.supported_formats == [stt.AudioFormats.WAV]

    # The engine that cannot take the audio is passed over.
    primary.mode = "fail"
    result = await _listen(hass, b"hola")
    assert result.result is stt.SpeechResultState.ERROR
    assert odd.heard == []


@pytest.mark.parametrize(
    ("kind", "engine", "facts", "attribute", "expected"),
    [
        (
            "tts",
            FakeTTS,
            {"languages": ["es-ES"], "default_language": "es-ES", "options": ["voice"]},
            "supported_languages",
            ["es-ES"],
        ),
        ("stt", FakeSTT, {"languages": ["es-ES"]}, "supported_languages", ["es-ES"]),
        (
            "conversation",
            None,
            {"languages": ["es-ES"], "streaming": True, "features": 1},
            "supported_languages",
            ["es-ES"],
        ),
    ],
)
async def test_what_the_primary_offers_survives_a_restart_without_it(
    hass: HomeAssistant, kind, engine, facts, attribute, expected
) -> None:
    """The primary's integration did not load: its entity is not there at all."""
    backup = (engine or FakeAgent)("backup")
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, kind, {})
    await hass.data[_COMPONENTS[kind]].async_add_entities([backup])
    chain_id = f"{kind}.{kind}_voice_fallback"
    mock_restore_cache_with_extra_data(
        hass, [(State(chain_id, "unknown"), {"primary": f"{kind}.primary", **facts})]
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"{kind.upper()} voice fallback",
        data={"kind": kind},
        options={"engines": [f"{kind}.primary", f"{kind}.backup"], "timeout": 0.2},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    chain = hass.data[_COMPONENTS[kind]].get_entity(chain_id)
    assert getattr(chain, attribute) == expected
    assert chain.extra_restore_state_data.as_dict()["primary"] == f"{kind}.primary"
    if kind == "conversation":
        assert chain.supports_streaming is True
        assert (
            chain.supported_features == conversation.ConversationEntityFeature.CONTROL
        )

    # What was remembered about another primary is not used.
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "engines": [f"{kind}.other", f"{kind}.backup"]}
    )
    await hass.async_block_till_done()
    chain = hass.data[_COMPONENTS[kind]].get_entity(chain_id)
    assert getattr(chain, attribute) == backup.supported_languages


async def test_conversation_agent_that_will_not_stop_is_not_replaced(
    hass: HomeAssistant,
) -> None:
    primary, backup = FakeAgent("primary", "stubborn"), FakeAgent("backup")
    await _setup(hass, "conversation", [primary, backup])

    result = await _ask(hass, "enciende la luz")
    # It may still be doing something, so nobody else is asked.
    assert result.response.response_type is intent.IntentResponseType.ERROR
    assert backup.asked == []
    primary.release.set()


async def test_conversation_prepares_every_agent(hass: HomeAssistant) -> None:
    primary, backup = FakeAgent("primary"), FakeAgent("backup")
    await _setup(hass, "conversation", [primary, backup])

    await conversation.async_prepare_agent(
        hass, "conversation.conversation_voice_fallback", "es"
    )
    assert primary.prepared == backup.prepared == ["es"]


# --- Config flow -----------------------------------------------------------


def test_every_kind_is_complete() -> None:
    """A kind needs its platform module, its flow step and its translations."""
    import importlib
    import json

    from custom_components.entity_fallback.config_flow import EntityFallbackConfigFlow
    from custom_components.entity_fallback.const import KINDS

    folder = Path(__file__).resolve().parent.parent / "custom_components" / DOMAIN
    steps = json.loads((folder / "translations" / "en.json").read_text())["config"][
        "step"
    ]
    for kind in KINDS:
        assert kind in steps, f"no step for {kind}"
        assert kind in steps["user"]["menu_options"], f"no menu entry for {kind}"
    for kind in KINDS:
        assert hasattr(EntityFallbackConfigFlow, f"async_step_{kind}")
        assert hasattr(
            importlib.import_module(f"custom_components.{DOMAIN}.{kind}"),
            "async_setup_entry",
        )


_CHAIN = {"timeout": 4, "cooldown": 60, "per_engine": False}


async def _start_flow(hass: HomeAssistant, kind: str = "tts") -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": kind}
    )


async def test_flow_creates_a_chain_and_options_reorder_it(hass: HomeAssistant) -> None:
    primary, backup = FakeTTS("primary"), FakeTTS("backup")
    assert await async_setup_component(hass, "tts", {})
    await hass.data[tts.DATA_COMPONENT].async_add_entities([primary, backup])

    result = await _start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            **_CHAIN,
            "name": "TTS voice fallback",
            "engines": ["tts.primary", "tts.backup"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"]["overrides"] == {}
    await hass.async_block_till_done()
    assert await _speak(hass, "hola") == b"primary:hola"

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**_CHAIN, "engines": ["tts.backup", "tts.primary"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert await _speak(hass, "adios") == b"backup:adios"


async def test_flow_asks_for_each_engine_when_told_to(hass: HomeAssistant) -> None:
    primary, backup = FakeTTS("primary"), FakeTTS("backup", languages=["es", "en"])
    assert await async_setup_component(hass, "tts", {})
    await hass.data[tts.DATA_COMPONENT].async_add_entities([primary, backup])

    result = await _start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            **_CHAIN,
            "per_engine": True,
            "name": "TTS voice fallback",
            "engines": ["tts.primary", "tts.backup"],
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "engine"
    assert result["description_placeholders"] == {
        "engine": "primary",
        "entity_id": "tts.primary",
        "position": "1",
        "total": "2",
    }
    # Nothing set for the primary: it gets no override at all.
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "engine"
    assert result["description_placeholders"]["entity_id"] == "tts.backup"
    # The engine's own languages are offered.
    language = result["data_schema"].schema["language"]
    assert [o["value"] for o in language.config["options"]] == ["en", "es"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "language": "es",
            "voice": "lucia",
            "timeout": 9,
            "other_options": {"speed": 2},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"]["overrides"] == {
        "tts.backup": {
            "language": "es",
            "options": {"speed": 2, "voice": "lucia"},
            "timeout": 9.0,
        }
    }


async def test_options_keep_engine_settings_and_show_them(hass: HomeAssistant) -> None:
    overrides = {
        "tts.backup": {"language": "en_US", "options": {"voice": "amy", "speed": 2}},
        "tts.spare": {"timeout": 3},
    }
    entry = await _setup(
        hass,
        "tts",
        [FakeTTS("primary"), FakeTTS("backup"), FakeTTS("spare")],
        overrides=overrides,
    )

    # Without the per-engine forms, settings stay; those of a removed engine go.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**_CHAIN, "engines": ["tts.primary", "tts.backup"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["overrides"] == {"tts.backup": overrides["tts.backup"]}

    # With them, each form opens on what the engine has, and emptying it clears it.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**_CHAIN, "per_engine": True, "engines": ["tts.primary", "tts.backup"]},
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    shown = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert shown == {"language": "en_US", "voice": "amy", "other_options": {"speed": 2}}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"other_options": "not a mapping"}
    )
    assert result["errors"] == {"other_options": "invalid_options"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["overrides"] == {}


async def test_stt_engine_form_has_no_voice(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "stt", {})
    await hass.data[stt.DATA_COMPONENT].async_add_entities([FakeSTT("primary")])

    result = await _start_flow(hass, "stt")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**_CHAIN, "per_engine": True, "name": "x", "engines": ["stt.primary"]},
    )
    assert [str(key) for key in result["data_schema"].schema] == [
        "language",
        "timeout",
        "pass_on_empty",
    ]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"pass_on_empty": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"]["overrides"] == {"stt.primary": {"pass_on_empty": True}}


async def test_stt_engine_form_shows_and_clears_pass_on_empty(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(
        hass,
        "stt",
        [FakeSTT("primary")],
        overrides={"stt.primary": {"pass_on_empty": True}},
    )

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**_CHAIN, "per_engine": True, "engines": ["stt.primary"]}
    )
    shown = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert shown == {"pass_on_empty": True}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"pass_on_empty": False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["overrides"] == {}


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("tts", "TTS fallback"),
        ("stt", "STT fallback"),
        ("conversation", "Conversation fallback"),
    ],
)
async def test_flow_suggests_a_name_per_kind(
    hass: HomeAssistant, kind: str, name: str
) -> None:
    result = await _start_flow(hass, kind)

    key = next(k for k in result["data_schema"].schema if str(k) == "name")
    assert key.default() == name


@pytest.mark.parametrize(
    ("engines", "error"),
    [([], "no_engines"), (["tts.primary", "tts.primary"], "duplicate_engines")],
)
async def test_flow_rejects_bad_chains(hass: HomeAssistant, engines, error) -> None:
    result = await _start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**_CHAIN, "name": "x", "engines": engines}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"engines": error}


async def test_flow_rejects_a_chain_inside_a_chain(hass: HomeAssistant) -> None:
    await _setup(hass, "tts", [FakeTTS("primary")])

    result = await _start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**_CHAIN, "name": "x", "engines": ["tts.tts_voice_fallback"]},
    )
    assert result["errors"] == {"engines": "nested_fallback"}


def test_translations_cover_the_same_strings() -> None:
    import json

    folder = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / DOMAIN
        / "translations"
    )

    def keys(node, path=""):
        if isinstance(node, dict):
            return {
                k for name, child in node.items() for k in keys(child, f"{path}.{name}")
            }
        return {path}

    english = keys(json.loads((folder / "en.json").read_text()))
    for other in folder.glob("*.json"):
        assert keys(json.loads(other.read_text())) == english, other.name


# --- Upkeep ----------------------------------------------------------------


async def test_renaming_the_chain_renames_its_entities_but_not_their_ids(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass, "tts", [FakeTTS("primary")])

    hass.config_entries.async_update_entry(entry, title="Voz de casa")
    await hass.async_block_till_done()

    assert hass.states.get("tts.tts_voice_fallback").name == "Voz de casa"
    assert (
        hass.states.get("sensor.tts_voice_fallback_served_by").name
        == "Voz de casa served by"
    )
    assert await _speak(hass, "hola") == b"primary:hola"


async def test_chain_follows_an_engine_whose_entity_id_changes(
    hass: HomeAssistant,
) -> None:
    primary, backup = FakeTTS("primary", "fail"), FakeTTS("backup")
    backup._attr_unique_id = "backup"
    entry = await _setup(
        hass, "tts", [primary, backup], overrides={"tts.backup": {"language": "en_US"}}
    )

    er.async_get(hass).async_update_entity("tts.backup", new_entity_id="tts.reserva")
    await hass.async_block_till_done()

    assert entry.options["engines"] == ["tts.primary", "tts.reserva"]
    assert entry.options["overrides"] == {"tts.reserva": {"language": "en_US"}}
    assert await _speak(hass, "hola") == b"backup:hola"
    assert backup.calls[-1][1] == "en_US"


async def test_engine_that_no_longer_exists_is_raised_as_a_repair(
    hass: HomeAssistant,
) -> None:
    backup = FakeTTS("backup")
    backup._attr_unique_id = "backup"
    entry = await _setup(hass, "tts", [FakeTTS("primary"), backup])
    issues = ir.async_get(hass)
    issue_id = f"missing_engines_{entry.entry_id}"
    assert issues.async_get_issue(DOMAIN, issue_id) is None

    er.async_get(hass).async_remove("tts.backup")
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_placeholders == {
        "chain": "TTS voice fallback",
        "engines": "tts.backup",
    }

    # Taking it out of the chain settles it.
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "engines": ["tts.primary"]}
    )
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_cache_that_cannot_be_cleaned_is_reported_once(
    hass: HomeAssistant, monkeypatch, caplog
) -> None:
    await _setup(hass, "tts", [FakeTTS("primary", "fail"), FakeTTS("backup")])
    # Not the layout the eviction expects; these requests do not use the files.
    monkeypatch.setattr(hass.data[tts.DATA_TTS_MANAGER], "cache_dir", None)

    for phrase in ("uno", "dos"):
        assert await _speak(hass, phrase) == f"backup:{phrase}".encode()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, "tts_cache_unsupported") is not None
    )
    assert caplog.text.count("Could not remove the fallback audio") == 1


async def test_diagnostics_describe_the_chain(hass: HomeAssistant) -> None:
    from custom_components.entity_fallback.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = await _setup(hass, "tts", [FakeTTS("primary", "fail"), FakeTTS("backup")])
    assert await _speak(hass, "hola") == b"backup:hola"

    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["chain"]["problem"] is True
    assert data["chain"]["served_by"] == "tts.backup"
    primary, backup = data["engines"]
    assert primary["skipped"] is True
    assert primary["failure"]["error"] == "boom"
    assert backup["exists"] is True
    assert backup["failure"] is None


async def test_diagnostics_redact_engine_options(hass: HomeAssistant) -> None:
    from custom_components.entity_fallback.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    options = {"voice": "amy", "api_key": "hunter2", "extra": {"token": "hunter2"}}
    overrides = {
        "tts.primary": {"language": "es-ES"},
        "tts.backup": {"language": "en_US", "options": options},
    }
    entry = await _setup(
        hass, "tts", [FakeTTS("primary"), FakeTTS("backup")], overrides=overrides
    )

    data = await async_get_config_entry_diagnostics(hass, entry)
    assert "hunter2" not in str(data)
    redacted = {"voice": "amy", "api_key": "**REDACTED**", "extra": "**REDACTED**"}
    assert data["engines"][1]["options"] == redacted
    assert data["entry"]["options"]["overrides"] == {
        "tts.primary": {"language": "es-ES"},
        "tts.backup": {"language": "en_US", "options": redacted},
    }
    # The chain itself keeps the real values.
    assert entry.options["overrides"] == overrides
    assert entry.runtime_data.engines[1].options == options
