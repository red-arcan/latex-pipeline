from __future__ import annotations

import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List

import google.generativeai as genai
import PIL.Image
from google.api_core import exceptions as google_exceptions

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None


BASE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = BASE_DIR / "assets"
INPUT_DIR = BASE_DIR / "input"
LATEX_OUTPUT_DIR = BASE_DIR / "latex_output"
PDF_OUTPUT_DIR = BASE_DIR / "pdf_output"
TEMPLATE_BASE_DIR = BASE_DIR / "template_base"
WORKING_DIR_PREFIX = "temp_build"

DEFAULT_MAX_EXERCISES_PER_PDF = 4
SHUFFLE_BEFORE_CHUNKING = True
GEMINI_MODEL = "gemini-3-flash-preview"
GEMINI_TIMEOUT_SECONDS = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "600"))
XELATEX_TIMEOUT_SECONDS = int(os.getenv("XELATEX_TIMEOUT_SECONDS", "600"))
SEPARATOR = "%%%SEPARATOR%%%"
RAW_DUMP_SEPARATOR = (
    "\n\n% ==========================================\n"
    "% ESERCIZIO ESTRATTO\n"
    "% ==========================================\n\n"
)

SUPPORTED_IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".webp",
    ".tif",
    ".tiff",
}

STANDARD_PROMPT = (
    "Analyze this image and convert the entire content (text, formulas, tables) "
    "into pure LaTeX code. Do not use markdown blocks."
)

MIX_PROMPT = (
    "Analyze this image and extract all distinct exercises. Separate each exercise with "
    f"{SEPARATOR}. CRITICAL: Do NOT include the original exercise numbers or letters "
    "(e.g., remove '1.', '2)', 'Exercise 5', etc.). Just return the raw text and math "
    "for the exercise body."
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("quiz_generator")


class GeminiConnectionError(Exception):
    pass


class TemplateBaseMissingError(Exception):
    pass


class PdfCompilationError(Exception):
    pass


class MissingImagesError(Exception):
    pass


class Colors:
    RED = "\033[91m"
    YELLOW = "\033[93m"
    GREEN = "\033[92m"
    CYAN = "\033[96m"
    RESET = "\033[0m"


class Spinner:
    def __init__(self, message: str):
        self.message = message
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _spin(self) -> None:
        symbols = "|/-\\"
        idx = 0
        while not self._stop_event.is_set():
            symbol = symbols[idx % len(symbols)]
            sys.stdout.write(f"{symbol}\b")
            sys.stdout.flush()
            time.sleep(0.12)
            idx += 1

    def __enter__(self) -> "Spinner":
        sys.stdout.write(f"{self.message} ")
        sys.stdout.flush()
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join()
        sys.stdout.write("fatto.\n")
        sys.stdout.flush()


def print_info(message: str) -> None:
    print(f"{Colors.CYAN}{message}{Colors.RESET}")


def print_success(message: str) -> None:
    print(f"{Colors.GREEN}{message}{Colors.RESET}")


def print_warning(message: str) -> None:
    print(f"{Colors.YELLOW}{message}{Colors.RESET}")


def print_error(message: str) -> None:
    print(f"{Colors.RED}{message}{Colors.RESET}")


def graceful_exit() -> None:
    input("Premi INVIO per uscire...")


def ensure_directories() -> None:
    for folder in (INPUT_DIR, LATEX_OUTPUT_DIR, PDF_OUTPUT_DIR, ASSETS_DIR):
        folder.mkdir(parents=True, exist_ok=True)


def clean_latex(text: str) -> str:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:latex)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    cleaned = re.sub(
        r"\\documentclass.*?\\begin\{document\}",
        "",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )
    cleaned = re.sub(r"\\end\{document\}", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w\s-]", "", name, flags=re.UNICODE).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "output_quiz"


def escape_latex_text(text: str) -> str:
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    escaped = text
    for source, target in replacements.items():
        escaped = escaped.replace(source, target)
    return escaped


def prompt_operating_mode() -> str:
    print()
    print("Seleziona la modalita operativa:")
    print("1) Conversione Standard (1 Immagine = 1 PDF con layout aziendale)")
    print("2) Mescola Esercizi (Estrai, mescola e dividi in piu PDF)")
    print()

    while True:
        choice = input("Inserisci 1 o 2: ").strip()
        if choice in {"1", "2"}:
            print()
            return choice
        print_warning("Scelta non valida. Inserisci 1 oppure 2.")


def prompt_mashup_inputs() -> tuple[str, str, str, int]:
    title = input("Inserisci il titolo della verifica: ").strip()
    if not title:
        title = "Verifica"

    valid_subjects = {"matematica", "fisica"}
    subject = ""
    while subject not in valid_subjects:
        subject = input("Inserisci la materia (matematica/fisica): ").strip().lower()
        if subject not in valid_subjects:
            print_warning("Valore non valido. Scrivi 'matematica' oppure 'fisica'.")

    topic = input("Inserisci l'argomento (opzionale): ").strip()

    while True:
        raw_max = input("Quanti esercizi vuoi inserire al massimo in ogni PDF? ").strip()
        try:
            max_exercises = int(raw_max)
            if max_exercises > 0:
                break
            print_warning("Inserisci un numero intero maggiore di zero.")
        except ValueError:
            print_warning("Inserisci un numero intero valido.")

    return title, subject, topic, max_exercises


def list_input_images() -> List[Path]:
    return [
        path
        for path in sorted(INPUT_DIR.iterdir())
        if path.is_file() and path.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS
    ]


def resolve_xelatex_executable() -> str:
    configured_path = os.getenv("XELATEX_PATH", "").strip()
    if configured_path:
        configured = Path(configured_path)
        if configured.exists():
            return str(configured)
        raise FileNotFoundError(f"XELATEX_PATH impostata ma non valida: {configured_path}")

    from_path = shutil.which("xelatex")
    if from_path:
        return from_path

    texlive_root = Path("C:/texlive")
    if texlive_root.exists():
        candidates = sorted(
            texlive_root.glob("*/bin/windows/xelatex.exe"),
            reverse=True,
        )
        if candidates:
            return str(candidates[0])

    miktex_candidates = [
        Path("C:/Program Files/MiKTeX/miktex/bin/x64/xelatex.exe"),
        Path("C:/Program Files/MiKTeX/miktex/bin/xelatex.exe"),
        Path(os.path.expandvars(r"%LOCALAPPDATA%/Programs/MiKTeX/miktex/bin/x64/xelatex.exe")),
        Path(os.path.expandvars(r"%LOCALAPPDATA%/Programs/MiKTeX/miktex/bin/xelatex.exe")),
    ]
    for candidate in miktex_candidates:
        if candidate.exists():
            return str(candidate)

    raise FileNotFoundError(
        "XeLaTeX non trovato. Installa TeX Live/MiKTeX oppure imposta XELATEX_PATH."
    )


def extract_response_text(response: object) -> str:
    text = ""
    try:
        text = (response.text or "").strip()
    except Exception:
        text = ""

    if text:
        return text

    candidates = getattr(response, "candidates", []) or []
    chunks: List[str] = []
    for candidate in candidates:
        finish_reason = getattr(candidate, "finish_reason", None)
        if finish_reason and str(finish_reason) == "SAFETY":
            raise RuntimeError("Candidato Gemini bloccato dai filtri di sicurezza.")

        content = getattr(candidate, "content", None)
        if not content:
            continue
        for part in getattr(content, "parts", []) or []:
            part_text = getattr(part, "text", None)
            if part_text:
                chunks.append(part_text)

    return "\n".join(chunks).strip()


def request_latex_from_image(
    model: genai.GenerativeModel,
    image_path: Path,
    prompt: str,
) -> str:
    try:
        with PIL.Image.open(image_path) as image:
            with Spinner(f"Analisi di '{image_path.name}' con Gemini in corso"):
                response = model.generate_content(
                    [prompt, image],
                    request_options={"timeout": GEMINI_TIMEOUT_SECONDS},
                )
    except google_exceptions.ResourceExhausted as exc:
        raise GeminiConnectionError("Quota Gemini esaurita.") from exc
    except google_exceptions.PermissionDenied as exc:
        raise GeminiConnectionError("Richiesta Gemini non autorizzata.") from exc
    except google_exceptions.DeadlineExceeded as exc:
        raise GeminiConnectionError("Timeout durante la chiamata a Gemini.") from exc
    except google_exceptions.GoogleAPICallError as exc:
        raise GeminiConnectionError("Errore di rete/chiamata API Gemini.") from exc
    except Exception as exc:
        raise RuntimeError(f"Errore inatteso durante l'analisi dell'immagine: {exc}") from exc

    prompt_feedback = getattr(response, "prompt_feedback", None)
    block_reason = getattr(prompt_feedback, "block_reason", None) if prompt_feedback else None
    if block_reason and str(block_reason) != "BLOCK_REASON_UNSPECIFIED":
        raise RuntimeError(f"Risposta bloccata dai filtri di sicurezza Gemini: {block_reason}")

    raw_text = extract_response_text(response)
    if not raw_text:
        raise RuntimeError("Gemini non ha restituito contenuto utile per questa immagine.")

    return clean_latex(raw_text)


def extract_exercises_from_image(model: genai.GenerativeModel, image_path: Path) -> List[str]:
    cleaned_text = request_latex_from_image(model=model, image_path=image_path, prompt=MIX_PROMPT)
    return [chunk.strip() for chunk in cleaned_text.split(SEPARATOR) if chunk.strip()]


def extract_full_latex_from_image(model: genai.GenerativeModel, image_path: Path) -> str:
    return request_latex_from_image(model=model, image_path=image_path, prompt=STANDARD_PROMPT)


def save_raw_exercises_dump(document_title: str, all_exercises: List[str]) -> Path:
    raw_dump_name = f"{sanitize_filename(document_title)}_RAW_DUMP.tex"
    raw_dump_path = LATEX_OUTPUT_DIR / raw_dump_name
    raw_dump_content = RAW_DUMP_SEPARATOR.join(all_exercises).strip() + "\n"
    raw_dump_path.write_text(raw_dump_content, encoding="utf-8")
    return raw_dump_path


def build_introduction_content(title: str, topic: str) -> str:
    title_block_lines = [
        r"\begin{center}",
        rf"\Huge\textbf{{{escape_latex_text(title)}}}\\",
    ]
    if topic.strip():
        title_block_lines.append(rf"\Large {escape_latex_text(topic)}")
    title_block_lines.append(r"\end{center}")
    return "\n".join(title_block_lines) + "\n"


def build_core_content_standard(latex_block: str) -> str:
    return latex_block.strip() + "\n"


def build_core_content_enumerated(chunk: List[str]) -> str:
    latex_content = "\\begin{enumerate}\n"
    for ex in chunk:
        body = ex.strip()
        if body:
            latex_content += f"\\item {body}\n\\vspace{{1cm}}\n"
    latex_content += "\\end{enumerate}\n"
    return latex_content


def build_working_tree_with_sections(
    title: str,
    topic: str,
    core_content: str,
    temp_build_dir: Path,
) -> None:
    if not TEMPLATE_BASE_DIR.exists():
        raise TemplateBaseMissingError(
            "Errore: Cartella 'template_base' non trovata. Impossibile generare il PDF."
        )

    shutil.copytree(TEMPLATE_BASE_DIR, temp_build_dir, dirs_exist_ok=True)

    sections_dir = temp_build_dir / "sections"
    intro_path = sections_dir / "introduction.tex"
    core_path = sections_dir / "core.tex"
    if not intro_path.exists() or not core_path.exists():
        raise FileNotFoundError(
            "File template mancanti nella cartella sections "
            f"({intro_path.name}, {core_path.name})."
        )

    introduction_content = build_introduction_content(title=title, topic=topic)
    intro_path.write_text(introduction_content, encoding="utf-8")
    core_path.write_text(core_content, encoding="utf-8")


def compile_temp_build_to_pdf(
    xelatex_executable: str,
    temp_build_dir: Path,
    output_pdf_name: str,
) -> Path:
    if not temp_build_dir.exists():
        raise FileNotFoundError(f"Cartella temporanea non trovata: {temp_build_dir}")

    command = [
        xelatex_executable,
        "-interaction=nonstopmode",
        "main.tex",
    ]

    try:
        for run_idx in range(2):
            with Spinner(f"Compilazione XeLaTeX (passaggio {run_idx + 1}/2) in corso"):
                result = subprocess.run(
                    command,
                    cwd=temp_build_dir,
                    capture_output=True,
                    text=True,
                    timeout=XELATEX_TIMEOUT_SECONDS,
                    check=False,
                )
            if result.returncode != 0:
                tail = "\n".join(result.stdout.splitlines()[-25:])
                raise PdfCompilationError(
                    "Compilazione XeLaTeX non riuscita.\n"
                    f"Pass: {run_idx + 1}/2\n"
                    f"Exit code: {result.returncode}\n"
                    f"Compiler output tail:\n{tail}\n"
                    f"{result.stderr.strip()}"
                )

        built_pdf = temp_build_dir / "main.pdf"
        if not built_pdf.exists():
            raise PdfCompilationError(f"Compilazione completata ma PDF assente: {built_pdf}")

        output_pdf = PDF_OUTPUT_DIR / output_pdf_name
        if output_pdf.exists():
            output_pdf.unlink()
        shutil.move(str(built_pdf), str(output_pdf))
        return output_pdf
    except subprocess.TimeoutExpired as exc:
        raise PdfCompilationError("Timeout durante la compilazione XeLaTeX.") from exc
    finally:
        if temp_build_dir.exists():
            shutil.rmtree(temp_build_dir, ignore_errors=True)


def chunk_exercises(exercises: List[str], chunk_size: int) -> List[List[str]]:
    return [exercises[i : i + chunk_size] for i in range(0, len(exercises), chunk_size)]


def generate_chunked_pdfs(
    all_exercises: List[str],
    title: str,
    topic: str,
    xelatex_executable: str,
    max_exercises_per_pdf: int,
) -> List[Path]:
    if SHUFFLE_BEFORE_CHUNKING:
        random.shuffle(all_exercises)

    exercise_chunks = chunk_exercises(all_exercises, max_exercises_per_pdf)
    generated_files: List[Path] = []

    for index, chunk in enumerate(exercise_chunks, start=1):
        temp_build_dir = BASE_DIR / f"{WORKING_DIR_PREFIX}_{index}"
        core_content = build_core_content_enumerated(chunk)
        build_working_tree_with_sections(
            title=title,
            topic=topic,
            core_content=core_content,
            temp_build_dir=temp_build_dir,
        )

        output_name = f"{sanitize_filename(title)}_Parte_{index}.pdf"
        output_pdf = compile_temp_build_to_pdf(
            xelatex_executable=xelatex_executable,
            temp_build_dir=temp_build_dir,
            output_pdf_name=output_name,
        )
        generated_files.append(output_pdf)
        print_success(f"Generato {output_pdf.name} con {len(chunk)} esercizi.")

    return generated_files


def process_standard_mode(api_key: str) -> List[Path]:
    images = list_input_images()
    if not images:
        raise MissingImagesError(
            "Nessuna immagine trovata nella cartella 'input/'. Inserisci le immagini e riavvia."
        )

    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(GEMINI_MODEL)
    xelatex_executable = resolve_xelatex_executable()

    generated_files: List[Path] = []
    for index, image_path in enumerate(images, start=1):
        logger.info("Elaborazione immagine (modalita standard): %s", image_path.name)

        latex_block = extract_full_latex_from_image(model=model, image_path=image_path)
        core_content = build_core_content_standard(latex_block)

        converted_base = f"{image_path.stem}_Converted"
        tex_output = LATEX_OUTPUT_DIR / f"{converted_base}.tex"
        tex_output.write_text(core_content, encoding="utf-8")

        temp_build_dir = BASE_DIR / f"{WORKING_DIR_PREFIX}_standard_{index}"
        build_working_tree_with_sections(
            title=f"Conversione: {image_path.stem}",
            topic="",
            core_content=core_content,
            temp_build_dir=temp_build_dir,
        )

        output_pdf = compile_temp_build_to_pdf(
            xelatex_executable=xelatex_executable,
            temp_build_dir=temp_build_dir,
            output_pdf_name=f"{converted_base}.pdf",
        )
        generated_files.append(output_pdf)
        print_success(f"Generati {tex_output.name} e {output_pdf.name}.")

    return generated_files


def process_mashup_mode(api_key: str) -> List[Path]:
    title, _subject, topic, max_exercises_per_pdf = prompt_mashup_inputs()

    images = list_input_images()
    if not images:
        raise MissingImagesError(
            "Nessuna immagine trovata nella cartella 'input/'. Inserisci le immagini e riavvia."
        )

    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(GEMINI_MODEL)

    all_exercises: List[str] = []
    for image_path in images:
        logger.info("Elaborazione immagine (modalita mescola): %s", image_path.name)
        try:
            extracted = extract_exercises_from_image(model=model, image_path=image_path)
        except GeminiConnectionError:
            raise
        except Exception as exc:
            logger.error("Errore durante l'analisi di %s: %s", image_path.name, exc)
            continue

        if not extracted:
            logger.warning("Nessun esercizio estratto da %s", image_path.name)
            continue

        logger.info("Estratti %s esercizi da %s", len(extracted), image_path.name)
        all_exercises.extend(extracted)

    if not all_exercises:
        raise RuntimeError("Nessun esercizio valido estratto. Controlla le immagini in input/.")

    raw_dump_path = save_raw_exercises_dump(title, all_exercises)
    print_info(f"Esercizi grezzi salvati in: {raw_dump_path}")

    xelatex_executable = resolve_xelatex_executable()
    return generate_chunked_pdfs(
        all_exercises=all_exercises,
        title=title,
        topic=topic,
        xelatex_executable=xelatex_executable,
        max_exercises_per_pdf=max_exercises_per_pdf,
    )


def main() -> None:
    ensure_directories()

    if load_dotenv is not None:
        load_dotenv(BASE_DIR / ".env")

    try:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError(
                "Chiave API mancante. Imposta la variabile d'ambiente GEMINI_API_KEY."
            )

        mode = prompt_operating_mode()
        if mode == "1":
            generated_pdfs = process_standard_mode(api_key=api_key)
            print_success(
                f"\n Creazione in modalita standard completata: generati {len(generated_pdfs)} PDF."
            )
        else:
            generated_pdfs = process_mashup_mode(api_key=api_key)
            print_success(
                f"\n Creazione in modalita mescola esercizi completata: generati {len(generated_pdfs)} PDF."
            )
    except GeminiConnectionError:
        print_error("Errore di connessione a Gemini. Riprova piu tardi.")
        graceful_exit()
    except MissingImagesError as exc:
        print_error(str(exc))
        graceful_exit()
    except TemplateBaseMissingError as exc:
        print_error(str(exc))
        graceful_exit()
    except PdfCompilationError:
        print_error(
            "Errore durante la generazione del PDF. Controlla il file di dump in latex_output per errori di sintassi."
        )
        graceful_exit()
    except FileNotFoundError as exc:
        print_error(f"File o risorsa non trovata: {exc}")
        graceful_exit()
    except Exception as exc:
        print_error(f"Errore imprevisto: {exc}")
        graceful_exit()


if __name__ == "__main__":
    main()
