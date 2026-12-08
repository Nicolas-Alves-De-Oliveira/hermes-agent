"""Sequence startup so the gateway never starts before profile restoration."""


async def initialize(configure, coordinator, start_gateway):
    await configure()
    await coordinator.restore()
    await start_gateway()

