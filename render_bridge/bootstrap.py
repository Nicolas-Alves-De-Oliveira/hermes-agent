"""Sequence startup so the gateway never starts before profile restoration."""


async def initialize(configure, start_dashboard, wait_dashboard, coordinator, start_gateway):
    await configure()
    await start_dashboard()
    await wait_dashboard()
    await coordinator.restore()
    await start_gateway()

