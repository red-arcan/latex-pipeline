from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List

import google.generativeai as genai
import PIL.Image
from google.api_core import exceptions as google_exceptions
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer


BASE_DIR = Path(__file__).resolve().parent
INPUT_DIR = BASE_DIR / "input"
LATEX_OUTPUT_DIR = BASE_DIR / "latex_output"
PDF_OUTPUT_DIR = BASE_DIR / "pdf_output"
ASSETS_DIR = BASE_DIR / "assets"

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".pdf"}
DEFAULT_GEMINI_MODEL = "gemini-3-flash-preview"
DEFAULT_QR_TEXT = "https://example.com"
GEMINI_PROMPT = (
    "Analyze this image and convert all text, tables, and mathematical formulas into pure "
    "LaTeX code. Return ONLY the LaTeX code, without any introductory text or markdown "
    "code blocks like ```latex."
)

# Optional script-level override; environment variable is still checked in main().
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("latex_pipeline")


@dataclass
class PipelineConfig:
    gemini_model: str = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    gemini_timeout_seconds: float = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "600"))
    max_pdf_pages: int = int(os.getenv("MAX_PDF_PAGES", "3"))
    qr_text: str = os.getenv("QR_TEXT", DEFAULT_QR_TEXT)
    pdflatex_path: str = os.getenv("PDFLATEX_PATH", "").strip()
    pdflatex_timeout_seconds: int = int(os.getenv("PDFLATEX_TIMEOUT_SECONDS", "120"))
    file_ready_retries: int = int(os.getenv("FILE_READY_RETRIES", "10"))
    file_ready_delay_seconds: float = float(os.getenv("FILE_READY_DELAY_SECONDS", "0.5"))


def ensure_directories() -> None:
    for folder in (INPUT_DIR, LATEX_OUTPUT_DIR, PDF_OUTPUT_DIR, ASSETS_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    logger.info("Directories ready.")


def is_supported_file(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_EXTENSIONS


def wait_for_file_ready(path: Path, retries: int, delay_seconds: float) -> None:
    previous_size = -1
    for _ in range(retries):
        if not path.exists():
            time.sleep(delay_seconds)
            continue
        size = path.stat().st_size
        if size > 0 and size == previous_size:
            return
        previous_size = size
        time.sleep(delay_seconds)
    raise TimeoutError(f"File is not stable yet: {path}")


def render_pdf_pages_to_images(pdf_path: Path, output_dir: Path, max_pages: int) -> List[Path]:
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise RuntimeError(
            "PDF support requires PyMuPDF. Install with: pip install pymupdf"
        ) from exc

    image_paths: List[Path] = []
    with fitz.open(pdf_path) as document:
        for page_index in range(min(len(document), max_pages)):
            page = document.load_page(page_index)
            pixmap = page.get_pixmap(alpha=False, dpi=200)
            image_path = output_dir / f"{pdf_path.stem}_page_{page_index + 1}.png"
            pixmap.save(str(image_path))
            image_paths.append(image_path)

    if not image_paths:
        raise ValueError(f"PDF has no pages: {pdf_path}")
    return image_paths


def clean_latex_response(raw_text: str) -> str:
    text = raw_text.strip()
    text = re.sub(r"^```(?:latex)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    text = re.sub(
        r"\\documentclass.*?\\begin\{document\}",
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    text = re.sub(r"\\end\{document\}", "", text, flags=re.IGNORECASE)
    return text.strip()


def build_latex_document(body_latex: str, qr_text: str) -> str:
    escaped_qr = qr_text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return (
        r"\documentclass[11pt]{article}" "\n"
        r"\usepackage[margin=1in]{geometry}" "\n"
        r"\usepackage{graphicx}" "\n"
        r"\usepackage{qrcode}" "\n"
        r"\usepackage{amsmath,amssymb}" "\n"
        r"\usepackage{booktabs}" "\n"
        r"\usepackage{longtable}" "\n"
        r"\usepackage{array}" "\n"
        r"\usepackage{float}" "\n"
        r"\usepackage{hyperref}" "\n"
        r"\usepackage{eso-pic}" "\n\n"
        r"\newcommand{\placelogo}{" "\n"
        r"  \AddToShipoutPictureBG*{" "\n"
        r"    \put(20,\LenToUnit{\paperheight-70pt}){" "\n"
        r"      \IfFileExists{../assets/logo.png}{\includegraphics[width=3cm]{../assets/logo.png}}{}" "\n"
        r"    }" "\n"
        r"  }" "\n"
        r"}" "\n\n"
        r"\newcommand{\placeqr}{" "\n"
        r"  \AddToShipoutPictureFG*{" "\n"
        r"    \put(\LenToUnit{\paperwidth-105pt},\LenToUnit{\paperheight-70pt}){\qrcode[height=2cm]{" + escaped_qr + r"}}" "\n"
        r"  }" "\n"
        r"}" "\n\n"
        r"\begin{document}" "\n"
        r"\placelogo" "\n"
        r"\placeqr" "\n"
        r"\vspace*{0.45cm}" "\n"
        + body_latex
        + "\n\n"
        + r"\end{document}"
        + "\n"
    )


def remove_auxiliary_files(stem: str) -> None:
    extensions = [".aux", ".log", ".out", ".toc", ".fls", ".fdb_latexmk"]
    for ext in extensions:
        aux_path = PDF_OUTPUT_DIR / f"{stem}{ext}"
        if aux_path.exists():
            aux_path.unlink()


def resolve_pdflatex_executable(configured_path: str) -> str:
    if configured_path:
        configured = Path(configured_path)
        if configured.exists():
            return str(configured)
        raise FileNotFoundError(
            f"PDFLATEX_PATH is set but invalid: {configured_path}"
        )

    from_path = shutil.which("pdflatex")
    if from_path:
        return from_path

    texlive_root = Path("C:/texlive")
    if texlive_root.exists():
        candidates = sorted(
            texlive_root.glob("*/bin/windows/pdflatex.exe"),
            reverse=True,
        )
        if candidates:
            return str(candidates[0])

    miktex_candidates = [
        Path("C:/Program Files/MiKTeX/miktex/bin/x64/pdflatex.exe"),
        Path("C:/Program Files/MiKTeX/miktex/bin/pdflatex.exe"),
    ]
    for candidate in miktex_candidates:
        if candidate.exists():
            return str(candidate)

    raise FileNotFoundError(
        "pdflatex executable not found. Install TeX Live/MiKTeX or set PDFLATEX_PATH "
        "to the full pdflatex executable path."
    )


class LatexPipeline:
    def __init__(self, api_key: str, config: PipelineConfig):
        self.config = config
        genai.configure(api_key=api_key)
        self.model = genai.GenerativeModel(config.gemini_model)
        self.pdflatex_executable = resolve_pdflatex_executable(config.pdflatex_path)
        logger.info("Using pdflatex executable: %s", self.pdflatex_executable)

    def convert_image_to_latex(self, image_path: Path) -> str:
        logger.info("AI converting image with Gemini model: %s", self.config.gemini_model)

        try:
            with PIL.Image.open(image_path) as image:
                response = self.model.generate_content(
                    [GEMINI_PROMPT, image],
                    request_options={"timeout": self.config.gemini_timeout_seconds},
                )
        except google_exceptions.ResourceExhausted as exc:
            raise RuntimeError(
                "Gemini quota limit reached (ResourceExhausted). Try again later or upgrade quota."
            ) from exc
        except google_exceptions.PermissionDenied as exc:
            raise RuntimeError(
                "Gemini request denied. Check GEMINI_API_KEY and project permissions."
            ) from exc
        except google_exceptions.InvalidArgument as exc:
            raise RuntimeError(f"Invalid Gemini request for {image_path.name}: {exc}") from exc
        except google_exceptions.DeadlineExceeded as exc:
            raise TimeoutError("Gemini API timeout during image conversion.") from exc
        except google_exceptions.GoogleAPICallError as exc:
            raise RuntimeError(f"Gemini API call failed: {exc}") from exc
        except Exception as exc:
            raise RuntimeError(f"Unexpected Gemini error: {exc}") from exc

        prompt_feedback = getattr(response, "prompt_feedback", None)
        block_reason = getattr(prompt_feedback, "block_reason", None) if prompt_feedback else None
        if block_reason and str(block_reason) != "BLOCK_REASON_UNSPECIFIED":
            raise RuntimeError(f"Gemini safety filter blocked the request: {block_reason}")

        text = ""
        try:
            text = (response.text or "").strip()
        except Exception:
            text = ""

        if not text:
            candidates = getattr(response, "candidates", []) or []
            extracted_parts: List[str] = []
            for candidate in candidates:
                finish_reason = getattr(candidate, "finish_reason", None)
                if finish_reason and str(finish_reason) == "SAFETY":
                    raise RuntimeError("Gemini candidate blocked by safety filters.")
                content = getattr(candidate, "content", None)
                if not content:
                    continue
                for part in getattr(content, "parts", []) or []:
                    part_text = getattr(part, "text", None)
                    if part_text:
                        extracted_parts.append(part_text)
            text = "\n".join(extracted_parts).strip()

        if not text:
            raise RuntimeError("Gemini returned an empty response.")

        return clean_latex_response(text)

    def _extract_latex_body(self, file_path: Path) -> str:
        if file_path.suffix.lower() == ".pdf":
            with tempfile.TemporaryDirectory() as temp_dir_str:
                temp_dir = Path(temp_dir_str)
                page_images = render_pdf_pages_to_images(
                    pdf_path=file_path,
                    output_dir=temp_dir,
                    max_pages=self.config.max_pdf_pages,
                )
                latex_pages = [self.convert_image_to_latex(image_path) for image_path in page_images]
            body = "\n\n\\newpage\n\n".join(page for page in latex_pages if page.strip())
            if not body.strip():
                raise RuntimeError("No LaTeX content extracted from PDF pages.")
            return body

        return self.convert_image_to_latex(file_path)

    def _compile_pdf(self, tex_path: Path) -> Path:
        logger.info("Compiling PDF with pdflatex...")
        command = [
            self.pdflatex_executable,
            "-interaction=nonstopmode",
            "-halt-on-error",
            "-output-directory",
            str(PDF_OUTPUT_DIR),
            str(tex_path),
        ]
        try:
            result = subprocess.run(
                command,
                cwd=BASE_DIR,
                capture_output=True,
                text=True,
                timeout=self.config.pdflatex_timeout_seconds,
                check=False,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                "pdflatex executable not found at runtime. "
                "Set PDFLATEX_PATH to a valid pdflatex.exe path."
            ) from exc
        if result.returncode != 0:
            summary = "\n".join(result.stdout.splitlines()[-25:])
            stderr = result.stderr.strip()
            raise RuntimeError(
                "LaTeX compilation failed.\n"
                f"Exit code: {result.returncode}\n"
                f"Compiler output tail:\n{summary}\n"
                f"{stderr}"
            )

        output_pdf = PDF_OUTPUT_DIR / f"{tex_path.stem}.pdf"
        if not output_pdf.exists():
            raise RuntimeError("Compilation finished but output PDF was not found.")
        remove_auxiliary_files(tex_path.stem)
        return output_pdf

    def process_file(self, file_path: Path) -> None:
        logger.info("File detected: %s", file_path.name)
        wait_for_file_ready(
            file_path,
            retries=self.config.file_ready_retries,
            delay_seconds=self.config.file_ready_delay_seconds,
        )

        body_latex = self._extract_latex_body(file_path)
        if not body_latex:
            raise RuntimeError("No LaTeX body extracted from the source file.")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        tex_filename = f"{file_path.stem}_{timestamp}.tex"
        tex_path = LATEX_OUTPUT_DIR / tex_filename

        full_document = build_latex_document(body_latex, self.config.qr_text)
        tex_path.write_text(full_document, encoding="utf-8")
        logger.info("LaTeX saved: %s", tex_path)

        output_pdf = self._compile_pdf(tex_path)
        logger.info("PDF generated: %s", output_pdf)


class InputFolderHandler(FileSystemEventHandler):
    def __init__(self, pipeline: LatexPipeline):
        self.pipeline = pipeline

    def _handle(self, raw_path: str) -> None:
        path = Path(raw_path)
        if not path.is_file():
            return
        if not is_supported_file(path):
            logger.info("Skipped unsupported file: %s", path.name)
            return

        try:
            self.pipeline.process_file(path)
        except Exception as exc:
            logger.error("Processing failed for %s: %s", path.name, exc)

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._handle(event.src_path)

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._handle(event.dest_path)


def main() -> None:
    ensure_directories()

    api_key = GEMINI_API_KEY or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise EnvironmentError(
            "Missing GEMINI_API_KEY variable/environment variable. "
            "Set it before running this script."
        )

    if not (ASSETS_DIR / "logo.png").exists():
        logger.warning("Logo not found at %s", ASSETS_DIR / "logo.png")

    config = PipelineConfig()
    try:
        pipeline = LatexPipeline(api_key=api_key, config=config)
    except FileNotFoundError as exc:
        raise EnvironmentError(str(exc)) from exc
    handler = InputFolderHandler(pipeline)

    observer = Observer()
    observer.schedule(handler, str(INPUT_DIR), recursive=False)
    observer.start()

    logger.info("Watching folder: %s", INPUT_DIR)
    logger.info("Drop .jpg, .png, or .pdf files into the input folder.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Stopping watcher...")
    finally:
        observer.stop()
        observer.join()


if __name__ == "__main__":
    main()
