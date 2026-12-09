import shutil
from pathlib import Path
from typing import Any
from pypdf import PdfReader
from config import settings
from core.schemas import ActionResult


class FileIntelligence:
    SUPPORTED_EXTS = {".pdf", ".txt", ".md", ".csv", ".json", ".py", ".js", ".html"}

    def extract_text(self, file_path: Path) -> str:
        ext = file_path.suffix.lower()
        if ext == ".pdf":
            reader = PdfReader(str(file_path))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n".join(pages).strip()
        return file_path.read_text(encoding="utf-8", errors="replace").strip()

    def save_uploaded_document(self, filename: str, raw_bytes: bytes) -> ActionResult:
        safe_name = Path(filename).name
        dest = settings.docs_dir / safe_name
        dest.write_bytes(raw_bytes)
        text = self.extract_text(dest)
        return ActionResult(
            success=True,
            message=f"Indexed '{safe_name}' ({len(text)} characters).",
            data={"filename": safe_name, "chars": len(text), "preview": text[:500]},
        )

    def list_documents(self) -> list[dict[str, Any]]:
        docs = []
        for f in sorted(settings.docs_dir.iterdir()):
            if f.is_file() and f.suffix.lower() in self.SUPPORTED_EXTS:
                docs.append({"filename": f.name, "size_kb": round(f.stat().st_size / 1024, 1)})
        return docs

    def search_documents(self, query: str, filename: str | None = None) -> ActionResult:
        terms = [t.lower() for t in query.split() if len(t) > 1]
        matches: list[dict[str, Any]] = []

        targets = [settings.docs_dir / Path(filename).name] if filename else list(settings.docs_dir.iterdir())
        for path in targets:
            if not path.is_file() or path.suffix.lower() not in self.SUPPORTED_EXTS:
                continue
            content = self.extract_text(path)
            if not terms:
                matches.append({"filename": path.name, "excerpt": content[:2500]})
                continue
            paragraphs = [p.strip() for p in content.split("\n\n") if p.strip()]
            scored = []
            for p in paragraphs:
                lower_p = p.lower()
                score = sum(lower_p.count(t) for t in terms)
                if score > 0:
                    scored.append((score, p))
            scored.sort(key=lambda x: x[0], reverse=True)
            if scored:
                top_passages = "\n---\n".join(p[:800] for _, p in scored[:3])
                matches.append({"filename": path.name, "excerpt": top_passages})

        return ActionResult(
            success=True,
            message=f"Found matches across {len(matches)} document(s).",
            data=matches,
        )

    def generate_report(self, filename: str, content: str) -> ActionResult:
        safe_name = Path(filename).name
        if not safe_name.endswith((".md", ".txt")):
            safe_name += ".md"
        out_path = settings.workspace_dir / safe_name
        out_path.write_text(content, encoding="utf-8")
        return ActionResult(
            success=True,
            message=f"Generated report at {out_path}",
            data={"path": str(out_path)},
        )

    def organize_workspace_by_type(self) -> ActionResult:
        moved = 0
        for item in list(settings.workspace_dir.iterdir()):
            if item.is_file():
                folder = settings.workspace_dir / (item.suffix.lstrip(".").upper() or "MISC")
                folder.mkdir(exist_ok=True)
                shutil.move(str(item), str(folder / item.name))
                moved += 1
        return ActionResult(success=True, message=f"Organized {moved} file(s) into categorized folders.")
