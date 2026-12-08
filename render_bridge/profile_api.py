"""Small in-process profile API for the Render bridge.

It calls Hermes's profile helpers directly, so the Render service does not need a second
dashboard server process just to list, create, or edit profiles.
"""
import asyncio
import re
from pathlib import Path


_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class LocalProfileAPI:
    def __init__(self, home: Path, redact):
        self.home = Path(home)
        self.redact = redact

    async def list_profiles(self):
        return await asyncio.to_thread(self._list_profiles)

    async def get_soul(self, name):
        return await asyncio.to_thread(self._get_soul, name)

    async def create(self, record, inherit_model=False):
        return await asyncio.to_thread(self._create, record, inherit_model)

    async def handle_request(self, method, path, body=None):
        try:
            if method == "GET" and path == "/api/profiles":
                return 200, {"profiles": await self.list_profiles()}
            if method == "POST" and path == "/api/profiles":
                return 200, await self.create_from_body(body)
            match = re.fullmatch(r"/api/profiles/([a-z0-9][a-z0-9_-]{0,63})/(soul|description|model)", path)
            if not match:
                return 404, {"error": "Not found"}
            name, field = match.groups()
            if method == "GET" and field == "soul":
                content = await self.get_soul(name)
                return 200, {"content": content, "exists": bool(content)}
            if method == "PUT" and field in {"soul", "description", "model"}:
                return await asyncio.to_thread(self._update, name, field, body)
            return 404, {"error": "Not found"}
        except FileExistsError:
            return 409, {"error": "Profile already exists"}
        except FileNotFoundError:
            return 404, {"error": "Profile not found"}
        except ValueError:
            return 400, {"error": "Invalid profile request"}
        except Exception:
            return 500, {"error": "Profile operation failed"}

    async def create_from_body(self, body):
        if not isinstance(body, dict):
            raise ValueError("Invalid profile request")
        name = self._name(body.get("name"), allow_default=False)
        source = body.get("clone_from") or "default"
        source = self._name(source, allow_default=True)
        description = body.get("description")
        soul = body.get("soul")
        if description is not None:
            description = self._text(description, 8192, "description")
        if soul is not None:
            soul = self._text(soul, 65536, "soul")
        model = self._text(body.get("model", ""), 256, "model")
        provider = self._text(body.get("provider", ""), 128, "provider")
        if bool(model) != bool(provider):
            if model and not provider:
                default = next((p for p in await self.list_profiles() if p.get("is_default")), {})
                if model == (default.get("model") or ""):
                    model = ""
                else:
                    raise ValueError("A provider is required for a non-default model")
            else:
                raise ValueError("Both provider and model are required")
        record = {
            "name": name, "description": description, "soul": soul,
            "model": model, "provider": provider, "clone_from": source,
        }
        return await self.create(record)

    def _list_profiles(self):
        from hermes_cli.profiles import list_profiles

        return [
            {
                "name": info.name,
                "path": str(info.path),
                "is_default": bool(info.is_default),
                "model": info.model,
                "provider": info.provider,
                "has_env": bool(info.has_env),
                "skill_count": int(info.skill_count or 0),
                "gateway_running": bool(info.gateway_running),
                "description": info.description or "",
                "description_auto": bool(info.description_auto),
                "display_name": info.display_name or "",
                "bot_title": info.bot_title or "",
                "ui_meta": info.ui_meta or {},
                "distribution_name": info.distribution_name,
                "distribution_version": info.distribution_version,
                "distribution_source": info.distribution_source,
                "has_alias": info.alias_path is not None,
            }
            for info in list_profiles(lazy_skill_count=True)
        ]

    def _get_soul(self, name):
        path = self._profile_dir(name) / "SOUL.md"
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8-sig")

    def _create(self, record, inherit_model=False):
        from hermes_cli.profile_provision import ProfileCreateRequest, provision_profile

        source = record.get("clone_from")
        if source is not None:
            self._profile_dir(source)
        request = ProfileCreateRequest(
            name=record["name"],
            clone_from=source,
            clone_config=source is not None,
            description=record.get("description"),
            soul=record.get("soul"),
            model="" if inherit_model else record.get("model", ""),
            provider="" if inherit_model else record.get("provider", ""),
            model_validate_in=self.home,
        )
        result = provision_profile(request)
        return {
            "ok": True,
            "name": record["name"],
            "path": str(result.path),
            "model_set": result.model_set,
            "soul_set": record.get("soul") is not None,
        }

    def _update(self, name, field, body):
        if not isinstance(body, dict):
            raise ValueError("Invalid profile request")
        profile_dir = self._profile_dir(name)
        if field == "soul":
            content = self._text(body.get("content"), 65536, "soul")
            from utils import atomic_write_text
            path = profile_dir / "SOUL.md"
            atomic_write_text(path, content, preserve_mode=True, create_mode=0o644)
            return 200, {"ok": True}
        if field == "description":
            description = self._text(body.get("description"), 8192, "description").strip()
            from hermes_cli.profiles import write_profile_meta
            write_profile_meta(profile_dir, description=description, description_auto=False)
            return 200, {"ok": True, "description": description, "description_auto": False}
        model = self._text(body.get("model"), 256, "model")
        provider = self._text(body.get("provider"), 128, "provider")
        if not model or not provider:
            raise ValueError("Both provider and model are required")
        from hermes_cli.profile_provision import write_profile_model
        write_profile_model(profile_dir, provider, model, validate_in=self.home)
        return 200, {"ok": True, "provider": provider, "model": model}

    def _profile_dir(self, name):
        name = self._name(name, allow_default=True)
        from hermes_cli.profiles import get_profile_dir, profile_exists
        if not profile_exists(name):
            raise FileNotFoundError("Profile not found")
        return get_profile_dir(name)

    @staticmethod
    def _name(value, *, allow_default):
        if not isinstance(value, str) or not _NAME.fullmatch(value):
            raise ValueError("Invalid profile name")
        if value == "default" and not allow_default:
            raise ValueError("The default profile cannot be created")
        return value

    def _text(self, value, limit, field):
        if not isinstance(value, str) or len(value.encode("utf-8")) > limit:
            raise ValueError("Invalid profile " + field)
        if self.redact(value) != value:
            raise ValueError("Profile text contains a possible secret")
        return value

