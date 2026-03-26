# AI LaTeX Quiz Generator

Strumento CLI in Python per convertire immagini in LaTeX con Gemini e generare PDF con XeLaTeX usando un template multi-file (`template_base`).

## Funzionalita principali

- Menu interattivo con 2 modalita operative.
- Estrazione contenuti da immagini con `gemini-3-flash-preview`.
- Compilazione PDF con `xelatex` (compatibile con `fontspec`).
- Salvataggio dump grezzo degli esercizi in `latex_output/`.
- Creazione del pdf compilato dal latex con template base in `pdf_output/`

## Modalita operative

All'avvio, il programma mostra questo menu:

1. **Conversione Standard (1 Immagine = 1 PDF con layout base)**
2. **Mescola Esercizi (Estrai, mescola e dividi in piu PDF)**

### Modalita 1 - Conversione Standard

Per ogni immagine in `input/`:

- Gemini converte l'intero contenuto in LaTeX (testo, formule, tabelle).
- Il contenuto viene iniettato in `template_base/sections/core.tex`.
- Viene compilato un PDF dedicato con XeLaTeX.
- Output generati:
  - `latex_output/<NomeFile>_Converted.tex`
  - `pdf_output/<NomeFile>_Converted.pdf`

### Modalita 2 - Mescola Esercizi

Flusso:

- Inserisci titolo, materia, argomento.
- Inserisci il numero massimo di esercizi per PDF.
- Gemini estrae esercizi distinti da tutte le immagini.
- Gli esercizi vengono mescolati e divisi in blocchi.
- Viene creato un dump completo in:
  - `latex_output/<Titolo>_RAW_DUMP.tex`
- Per ogni blocco viene generato un PDF:
  - `pdf_output/<Titolo>_Parte_1.pdf`
  - `pdf_output/<Titolo>_Parte_2.pdf`
  - ecc.

#### Numerazione automatica e contigua

In modalita 2, ogni chunk viene iniettato in LaTeX dentro un ambiente `enumerate`:

```latex
\begin{enumerate}
\item Esercizio 1
\vspace{1cm}
\item Esercizio 2
\vspace{1cm}
\end{enumerate}
```

Questo garantisce numerazione continua e pulita nel PDF, indipendente dalla numerazione originale nelle immagini.

## Requisiti

- Python **3.13+**
- **MiKTeX** oppure **TeX Live**
- Compilatore `xelatex` disponibile nel PATH (o variabile `XELATEX_PATH`)

### Nota importante per MiKTeX

In MiKTeX Console abilita **Install missing packages on-the-fly**.

## Installazione

0. Scarica **MiKTeX** (Il motore tipografico per LaTeX): 
  1. Scarica l'installer da [miktex.org/download](https://miktex.org/download).
  2. Procedi con l'installazione standard.
  3. **Passaggio Critico:** Apri la "MiKTeX Console" (dal menu Start di Windows), vai su **Settings** (Impostazioni) e alla voce *"You can choose whether missing packages are to be installed on-the-fly"*, seleziona **Always** (oppure "Yes"). Questo permette allo script di scaricare eventuali pacchetti grafici o font mancanti in totale autonomia senza bloccare lo script.


1. Clona il repository:

```bash
git clone https://github.com/<tuo-utente>/<tuo-repo>.git
cd <tuo-repo>/latex-pipeline
```

2. Crea e attiva un virtual environment.

Windows (PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Linux/macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

3. Installa dipendenze:

```bash
pip install -r requirements.txt
```

4. Crea `.env` in `latex-pipeline/`:

```env
GEMINI_API_KEY=la_tua_chiave_google_ai
```

## Struttura cartelle

- `input/`: immagini sorgente.
- `template_base/`: progetto LaTeX base (`main.tex`, `sections/`, `fonts/`, `images/`, ecc.).
- `assets/`: risorse aggiuntive opzionali.
- `latex_output/`: file `.tex` intermedi e dump RAW.
- `pdf_output/`: PDF finali.

## Utilizzo

Dalla cartella `latex-pipeline`:

```bash
python generate_quiz.py
```

Poi segui il menu a schermo scegliendo la modalita 1 o 2.

## Risoluzione dei Problemi (Troubleshooting)

Se lo script non funziona come previsto, inizia dai controlli rapidi sotto: spesso risolvono il 90% dei problemi. Se serve, poi usa gli esempi “Errore tipico -> Soluzione”.

### Controlli rapidi
- Stai eseguendo da `latex-pipeline/` (cioè lo stesso folder dove si trova `generate_quiz.py`).
- Ambiente virtuale attivo (se usi `.venv`) e dipendenze installate (`pip install -r requirements.txt`).
- `latex-pipeline/.env` presente con `GEMINI_API_KEY=...` (oppure la variabile d’ambiente `GEMINI_API_KEY` impostata).
- Cartella `input/` non vuota: contiene immagini con estensioni supportate (`.jpg .jpeg .png .bmp .webp .tif .tiff`).
- `template_base/` presente e completo (almeno `template_base/sections/introduction.tex` e `template_base/sections/core.tex`).
- XeLaTeX disponibile: o è nel `PATH`, oppure imposta `XELATEX_PATH` verso un `xelatex.exe` valido.

### Errori tipici -> Soluzione
Errore su Windows: `Activate.ps1 ... esecuzione di script è disabilitata...`

**Causa:** policy di PowerShell che blocca l’esecuzione di script.

**Soluzione:** apri PowerShell come Amministratore e lancia:
```powershell
Set-ExecutionPolicy Unrestricted -Scope CurrentUser
```

Conferma e riprova ad attivare `.venv`.

Errore Python: `ModuleNotFoundError: No module named 'google.generativeai'`

**Causa:** ambiente virtuale non attivo o dipendenze non installate nell’ambiente giusto.

**Soluzione:** attiva `.venv` e reinstalla le dipendenze:
```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Errore durante la generazione PDF: `xelatex non è riconosciuto come comando...` / `XeLaTeX non trovato`

**Causa:** XeLaTeX non è nel `PATH` oppure `XELATEX_PATH` punta a un path non valido.

**Soluzione:**
- Chiudi completamente terminale/VS Code e riapri (serve a ricaricare `PATH`).
- Se usi MiKTeX, verifica che esista `xelatex.exe` nella cartella `...\miktex\bin\...\`.
- In alternativa imposta `XELATEX_PATH` a un path valido, ad esempio:
  - `C:\Program Files\MiKTeX\miktex\bin\x64\xelatex.exe`

Chiave API mancante: `GEMINI_API_KEY...`

**Causa:** variabile d’ambiente mancante o `.env` non letto.

**Soluzione:** assicurati che `latex-pipeline/.env` esista e contenga:
```env
GEMINI_API_KEY=la_tua_chiave_google_ai
```

e poi rilancia `python generate_quiz.py`.

Nessuna immagine trovata: `input/ ...`

**Causa:** `input/` vuota oppure nomi/estensioni non supportati.

**Soluzione:** inserisci immagini supportate in `input/` e riprova.

Il processo resta su `Generazione PDF in corso...` per molti minuti

**Causa più comune:** MiKTeX sta scaricando/installando pacchetti o font e sta aspettando una conferma non visibile.

**Soluzione:** apri MiKTeX Console e imposta “Install missing packages on-the-fly” su **Always** (come indicato nei prerequisiti).

Timeout / lentezza eccessiva

Se serve, aumenta i timeout via variabili d’ambiente:
- `GEMINI_TIMEOUT_SECONDS` (default 600)
- `XELATEX_TIMEOUT_SECONDS` (default 600)

Errore di compilazione LaTeX / PDF non generato

**Causa:** Gemini può produrre LaTeX non compilabile (macro/pacchetti mancanti, sintassi non valida per il tuo template, caratteri speciali, ecc.) oppure il template può richiedere pacchetti/fogli mancanti.

**Soluzione pratica (la più efficace):** apri i file `.tex` presenti in `latex_output/` e correggi l’errore.
- Modalità 1: `latex_output/<NomeFile>_Converted.tex`
- Modalità 2: `latex_output/<Titolo>_RAW_DUMP.tex`

Poi riprova la compilazione.

Template non trovato: `template_base ...` / file mancanti in `sections/`

**Causa:** `template_base/` mancante o incompleta.

**Soluzione:** verifica che esistano almeno:
`template_base/sections/introduction.tex` e `template_base/sections/core.tex`.
