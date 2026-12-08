"""Render entrypoint for a single gateway and a private profile backup bridge."""
import asyncio
import os
import signal
import sys
from pathlib import Path

from aiohttp import web

from bootstrap import initialize
from coordinator import Coordinator
from credentials import ensure_profile_key
from github_store import GitHubStore
from profile_api import LocalProfileAPI
from proxy import build_app

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError("Missing required environment variable " + name)
    return value


async def _config_command(key, value, env):
    # Suppress command output: a value may contain a provider credential.
    child = await asyncio.create_subprocess_exec(
        "hermes", "config", "set", key, value,
        env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    if await child.wait() != 0:
        raise RuntimeError("Failed to configure " + key)


async def main():
    api_key = _required("API_SERVER_KEY")
    provider_key = _required("FREEAPI_API_KEY")
    model = _required("FREEAPI_MODEL")
    base_url = _required("FREEAPI_BASE_URL")
    repo = _required("HERMES_DATA_REPOSITORY")
    branch = _required("HERMES_DATA_BRANCH")
    token = _required("HERMES_DATA_GITHUB_TOKEN")
    port = int(os.environ.get("PORT", "10000"))
    home = Path(os.environ.get("HERMES_HOME", "/opt/data"))
    os.environ.update({"HOME": str(home), "HERMES_HOME": str(home)})
    env = dict(os.environ)
    # The GitHub write credential belongs to this supervisor, not to agents/tools.
    env.pop("HERMES_DATA_GITHUB_TOKEN", None)
    env.update({
        "API_SERVER_ENABLED": "true",
        "API_SERVER_HOST": "127.0.0.1",
        "API_SERVER_PORT": "8642",
    })

    # Use Hermes's own redactor, rejecting (not silently altering) potential secrets.
    from agent.redact import redact_sensitive_text
    redact = lambda text: redact_sensitive_text(text, force=True)
    store = GitHubStore(repository=repo, branch=branch, token=token, redact=redact)
    await store.start()
    profiles = LocalProfileAPI(home, redact)
    coordinator = Coordinator(
        profiles, store, redact,
        ensure_key=lambda name: ensure_profile_key(home, name, api_key),
    )
    ready = False
    children = []
    app = build_app(
        gateway_url="http://127.0.0.1:8642", api_key=api_key,
        profile_api=profiles, coordinator=coordinator,
        ready=lambda: ready,
    )
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()

    async def configure():
        # Keep the free Render gateway small: load only the Telegram transport by default.
        # Additional plugins can be explicitly enabled through a comma-separated env var.
        plugin_names = [
            name.strip() for name in os.environ.get(
                "HERMES_RENDER_ENABLED_PLUGINS", "telegram-platform"
            ).split(",") if name.strip()
        ]
        await _config_command(
            "plugins.enabled", __import__("json").dumps(plugin_names), env
        )
        for key, value in (
            ("model.provider", "custom"), ("model.default", model),
            ("model.base_url", base_url), ("model.api_key", provider_key),
            ("gateway.multiplex_profiles", "true"),
        ):
            await _config_command(key, value, env)

    async def start_gateway():
        children.append(await asyncio.create_subprocess_exec("hermes", "gateway", "run", env=env))

    try:
        await initialize(configure, coordinator, start_gateway)
        ready = True
        print("[render-bridge] Profile restoration complete; gateway starting", flush=True)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        watchers = [asyncio.create_task(child.wait()) for child in children]
        watchers.append(asyncio.create_task(stop.wait()))
        done, pending = await asyncio.wait(watchers, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if not stop.is_set():
            raise RuntimeError("A Hermes process stopped")
    finally:
        for child in children:
            if child.returncode is None:
                child.terminate()
        await asyncio.gather(*(child.wait() for child in children), return_exceptions=True)
        await store.close()
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Never print env values, API responses, paths with credentials or exception messages.
        print("[render-bridge] Startup failed: " + type(exc).__name__, file=sys.stderr, flush=True)
        raise SystemExit(1)

