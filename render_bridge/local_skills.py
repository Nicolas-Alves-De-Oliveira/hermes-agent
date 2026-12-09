"""Local skill catalog and bounded imports for Montana Mini."""
import base64
import io
import os
import re
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MAX_UPLOAD = 5 * 1024 * 1024
_MAX_UNPACKED = 20 * 1024 * 1024
_MAX_FILES = 250


class SkillsError(ValueError):
    pass


class LocalSkills:
    def __init__(self, home, bundled):
        self.home = Path(home).resolve()
        self.bundled = Path(bundled).resolve()
        self.custom = self.home / "skill-catalog"

    @staticmethod
    def _info(root, path, origin):
        folder = path.parent
        relative = folder.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8-sig")[:65536]
        description = ""
        if text.startswith("---"):
            for line in text.split("---", 2)[1].splitlines():
                if line.startswith("description:"):
                    description = line.split(":", 1)[1].strip().strip("\"'")[:500]
                    break
        return {"id": origin + ":" + relative, "name": folder.name, "description": description, "origin": origin}

    def catalog(self):
        entries = []
        for origin, root in (("incluida", self.bundled), ("enviada", self.custom)):
            if not root.is_dir():
                continue
            for path in root.rglob("SKILL.md"):
                try:
                    if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != root and root in p.parents):
                        continue
                    entries.append(self._info(root, path, origin))
                except (OSError, UnicodeError, ValueError):
                    continue
        entries.sort(key=lambda entry: (entry["name"].casefold(), entry["id"]))
        profiles_root = self.home / "profiles"
        profiles = sorted(p.name for p in profiles_root.iterdir() if p.is_dir() and not p.is_symlink() and _NAME.fullmatch(p.name)) if profiles_root.is_dir() else []
        return {"skills": entries, "agents": profiles}

    def _resolve_skill(self, skill_id):
        if not isinstance(skill_id, str) or len(skill_id) > 512:
            raise SkillsError("Skill inválida")
        for entry in self.catalog()["skills"]:
            if entry["id"] == skill_id:
                origin, relative = skill_id.split(":", 1)
                root = self.bundled if origin == "incluida" else self.custom
                folder = (root / Path(relative)).resolve()
                if root not in folder.parents or not (folder / "SKILL.md").is_file():
                    break
                return folder
        raise SkillsError("Skill não encontrada")

    def assign(self, agent, skill_id):
        if not isinstance(agent, str) or not _NAME.fullmatch(agent) or agent == "default":
            raise SkillsError("Agente inválido")
        if (self.home / "profiles").is_symlink():
            raise SkillsError("Pasta de perfis inválida")
        parent = (self.home / "profiles").resolve()
        profile = parent / agent
        if profile.is_symlink() or not profile.is_dir() or profile.resolve().parent != parent:
            raise SkillsError("Agente não encontrado")
        source = self._resolve_skill(skill_id)
        target_root = profile / "skills" / "montana"
        if target_root.is_symlink() or (profile / "skills").is_symlink():
            raise SkillsError("Pasta de Skills inválida")
        target_root.mkdir(parents=True, exist_ok=True)
        target = target_root / source.name
        if target.exists():
            raise SkillsError("Já existe uma Skill com esse nome no agente")
        if any(path.is_symlink() for path in source.rglob("*")):
            raise SkillsError("A Skill contém um link que não pode ser importado")
        with tempfile.TemporaryDirectory(prefix=".assign-", dir=target_root) as tmp:
            staged = Path(tmp) / "skill"
            shutil.copytree(source, staged, symlinks=False)
            os.rename(staged, target)
        return {"ok": True, "agent": agent, "name": source.name}

    def import_file(self, filename, encoded):
        if not isinstance(filename, str) or not isinstance(encoded, str) or len(encoded) > 8 * 1024 * 1024:
            raise SkillsError("Arquivo inválido ou muito grande")
        filename = filename.replace("\\", "/").split("/")[-1]
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise SkillsError("Arquivo inválido") from None
        if not raw or len(raw) > _MAX_UPLOAD:
            raise SkillsError("O arquivo deve ter até 5 MB")
        if self.custom.is_symlink():
            raise SkillsError("Catálogo local inválido")
        self.custom.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".import-", dir=self.custom) as tmp:
            stage = Path(tmp)
            if filename.lower().endswith(".md"):
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeError:
                    raise SkillsError("O arquivo .md deve estar em UTF-8") from None
                name = filename[:-3]
                if name.lower() == "skill":
                    match = re.search(r"(?m)^name:\s*['\"]?([a-zA-Z0-9_-]+)", text)
                    name = match.group(1) if match else ""
                if not text.startswith("---"):
                    clean_name = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")[:64]
                    if not _NAME.fullmatch(clean_name):
                        raise SkillsError("Nome da Skill inválido")
                    text = f"---\nname: {clean_name}\ndescription: Skill importada pelo usuário.\n---\n\n" + text
                (stage / "SKILL.md").write_text(text, encoding="utf-8")
                source = stage
            elif filename.lower().endswith(".zip"):
                try:
                    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                        files = archive.infolist()
                        if len(files) > _MAX_FILES or sum(item.file_size for item in files) > _MAX_UNPACKED:
                            raise SkillsError("ZIP excede os limites permitidos")
                        for item in files:
                            path = PurePosixPath(item.filename.replace("\\", "/"))
                            mode = item.external_attr >> 16
                            if path.is_absolute() or any(part in ("..", "") or ":" in part for part in path.parts) or stat.S_ISLNK(mode):
                                raise SkillsError("ZIP contém caminho inválido")
                            if item.is_dir():
                                continue
                            out = stage.joinpath(*path.parts)
                            out.parent.mkdir(parents=True, exist_ok=True)
                            with archive.open(item) as src, out.open("xb") as dst:
                                shutil.copyfileobj(src, dst)
                        indexes = list(stage.rglob("SKILL.md"))
                        if len(indexes) != 1:
                            raise SkillsError("O ZIP deve conter exatamente um arquivo SKILL.md")
                        source = indexes[0].parent
                        name = source.name if source != stage else filename[:-4]
                except (zipfile.BadZipFile, OSError):
                    raise SkillsError("Não foi possível ler o ZIP") from None
            else:
                raise SkillsError("Envie um arquivo .md ou .zip")
            name = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")[:64]
            if not _NAME.fullmatch(name):
                raise SkillsError("Nome da Skill inválido")
            target = self.custom / name
            if target.exists():
                raise SkillsError("Já existe uma Skill enviada com esse nome")
            shutil.copytree(source, target)
        return {"ok": True, "name": name, "id": "enviada:" + name}
