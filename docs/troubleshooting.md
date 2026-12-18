# Troubleshooting

## Questions

**Which engine answered, and why not the first?**
Look at the attributes of the "served by" sensor: each engine has its last error and whether it is being skipped. See [Entities](entities.md).

**A request in some language is refused.**
The chain accepts its primary's language codes only. See [The chain looks like its primary](configuration.md#the-chain-looks-like-its-primary).

**The primary is back, but the chain still uses a fallback.**
It is being skipped until its cooldown ends. See [the circuit breaker](how-it-works.md#circuit-breaker).

**A conversation agent failed and the next one was not tried.**
It had already called a tool or said something. See [Conversation chains](conversation.md#an-agent-is-only-replaced-while-it-has-done-nothing).

**A working conversation agent is treated as failed.**
It shows no sign of life within the timeout. Give it a longer one. See [the conversation timeout](conversation.md#timeout).

## Repairs

[![Open your repairs.](https://my.home-assistant.io/badges/repairs.svg)](https://my.home-assistant.io/redirect/repairs/)

**An engine no longer exists.**
The entity was deleted, so it is skipped on every request. Open the chain's settings and remove or replace it. An engine that is only off is not reported here; that is what the problem sensor is for.

**Fallback speech stays cached.**
Home Assistant changed how its text-to-speech cache works, so the [clean-up](tts.md#cache) was switched off until the next restart. Failover still works. Update the integration, or report it.

## Reporting a problem

Open an [issue](https://github.com/miguelangel-nubla/homeassistant-entity-fallback/issues) with:

- The diagnostics of the chain: **Settings → Devices & services → Entity Fallback**, the chain's menu, **Download diagnostics**. They hold the chain's settings and each engine's state. The values of an engine's options are redacted, except the voice.

  [![Open Entity Fallback in your Home Assistant.](https://my.home-assistant.io/badges/integration.svg)](https://my.home-assistant.io/redirect/integration/?domain=entity_fallback)

- The lines of the Home Assistant log that mention `entity_fallback`.
