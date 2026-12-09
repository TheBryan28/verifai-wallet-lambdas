"""extract: validates the uploaded document, extracts its text page by page, pseudonymizes
personal data and splits the contract into clauses, so the analyze step never sees the
original file.

Input (from Step Functions):  {"analysis_id", "bucket", "key", "size"}
Output:                       {"processed_key", "clause_count"}
Writes:                       processed/{analysis_id}/text.json

Errors are raised as named exceptions; Step Functions stores the class name in
the analysis error_message, so the app can show a specific message.
"""
import io
import json
import os
import re
import unicodedata
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

import progress

ANALYSES_TABLE = os.environ["ANALYSES_TABLE"]
TEXTRACT_REGION = os.environ.get("TEXTRACT_REGION", os.environ["AWS_REGION"])
MAX_SIZE_BYTES = int(os.environ.get("MAX_SIZE_BYTES", str(10 * 1024 * 1024)))
REQUIRE_CHECKSUM = os.environ.get("REQUIRE_CHECKSUM", "false").lower() == "true"
MIN_PDF_TEXT_CHARS = 200      # less than this from a PDF means it is a scan
MIN_HEADINGS = 3              # fewer headings than this: the document has no clause structure
MIN_CLAUSE_WORDS = 50         # shorter numbered items (5., 5.1) are merged into the previous clause
MIN_FORMAL_CLAUSE_WORDS = 15  # formal clauses (PRIMERA., CLÁUSULA 5) are merged only when this short
MAX_CLAUSE_WORDS = 800        # longer clauses are split by paragraphs
FALLBACK_BLOCK_WORDS = 400    # block size when no headings are found
FALLBACK_OVERLAP_WORDS = 50

s3 = boto3.client("s3")
dynamodb = boto3.client("dynamodb")
textract = boto3.client("textract", region_name=TEXTRACT_REGION)

MAGIC_BYTES = {
    "application/pdf": b"%PDF-",
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
}


class AnalysisNotFound(Exception):
    pass


class FileTooLarge(Exception):
    pass


class FileSizeMismatch(Exception):
    pass


class ChecksumMismatch(Exception):
    pass


class UnsupportedFileType(Exception):
    pass


class ContentTypeMismatch(Exception):
    pass


class EncryptedPdf(Exception):
    pass


class InvalidFile(Exception):
    pass


class ScannedPdfNotSupported(Exception):
    pass


class NoTextFound(Exception):
    pass


def lambda_handler(event, context):
    analysis_id = event["analysis_id"]
    bucket = event["bucket"]
    key = event["key"]

    analysis = load_analysis(analysis_id)
    head = s3.head_object(Bucket=bucket, Key=key, ChecksumMode="ENABLED")
    validate_object(head, analysis)

    data = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    content_type = detect_content_type(data)
    declared = analysis.get("content_type")
    if declared and declared != content_type:
        raise ContentTypeMismatch(f"Declared {declared}, received {content_type}")

    progress.set_stage(analysis_id, progress.EXTRACTING_TEXT)
    if content_type == "application/pdf":
        pages, method = extract_pdf(data), "pdf_text"
    else:
        pages, method = [extract_image(data)], "textract"

    progress.set_stage(analysis_id, progress.PROTECTING_PERSONAL_DATA, pages=len(pages))
    pages = remove_page_furniture([normalize_whitespace(page) for page in pages])
    pseudonymizer = Pseudonymizer()
    pages = pseudonymizer.apply_pages(pages)
    if sum(len(page) for page in pages) < 20:
        raise NoTextFound("The document does not contain readable text")

    progress.set_stage(analysis_id, progress.IDENTIFYING_CLAUSES)
    clauses = split_into_clauses(pages)

    processed_key = f"processed/{analysis_id}/text.json"
    s3.put_object(
        Bucket=bucket,
        Key=processed_key,
        ContentType="application/json",
        Body=json.dumps({
            "analysis_id": analysis_id,
            "country": analysis["country"],
            "content_type": content_type,
            "extraction_method": method,
            "pages": len(pages),
            "pii_replacements": pseudonymizer.counts(),
            "clauses": clauses,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False).encode("utf-8"),
    )
    return {"processed_key": processed_key, "clause_count": len(clauses)}


# ---------- validation ----------

def load_analysis(analysis_id):
    item = dynamodb.get_item(
        TableName=ANALYSES_TABLE, Key={"id": {"S": analysis_id}}, ConsistentRead=True
    ).get("Item")
    if not item:
        raise AnalysisNotFound(analysis_id)
    return {
        "country": item["country"]["S"],
        "content_type": item.get("content_type", {}).get("S"),
        "sha256": item.get("sha256", {}).get("S"),
        "size_bytes": int(item["size_bytes"]["N"]) if "size_bytes" in item else None,
    }


def validate_object(head, analysis):
    size = head["ContentLength"]
    if size > MAX_SIZE_BYTES:
        raise FileTooLarge(f"{size} bytes, limit is {MAX_SIZE_BYTES}")
    if analysis["size_bytes"] is not None and size != analysis["size_bytes"]:
        raise FileSizeMismatch(f"Declared {analysis['size_bytes']} bytes, received {size}")

    stored_checksum = head.get("ChecksumSHA256")
    if stored_checksum is None:
        if REQUIRE_CHECKSUM:
            raise ChecksumMismatch("The object was uploaded without a SHA-256 checksum")
    elif analysis["sha256"] and stored_checksum != analysis["sha256"]:
        raise ChecksumMismatch("The object checksum does not match the declared SHA-256")


def detect_content_type(data):
    # Trust the file's own bytes, not the Content-Type header or the file name
    for content_type, magic in MAGIC_BYTES.items():
        if data.startswith(magic):
            return content_type
    raise UnsupportedFileType("Only PDF, PNG and JPEG files are supported")


# ---------- text extraction ----------

def extract_pdf(data):
    """One text per page, so every clause can keep the page where it starts."""
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise EncryptedPdf("The PDF is password protected")
        pages = [page.extract_text() or "" for page in reader.pages]
    except PdfReadError as e:
        raise InvalidFile(f"The PDF could not be read: {e}") from e

    if sum(len(page.strip()) for page in pages) < MIN_PDF_TEXT_CHARS:
        # Scanned PDFs need asynchronous Textract (StartDocumentTextDetection)
        raise ScannedPdfNotSupported("The PDF has no text layer; upload a photo of each page instead")
    return pages


def extract_image(data):
    try:
        response = textract.detect_document_text(Document={"Bytes": data})
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code in ("DocumentTooLargeException", "ProvisionedThroughputExceededException"):
            raise FileTooLarge("The image is too large for text detection") from e
        if code in ("UnsupportedDocumentException", "BadDocumentException", "InvalidParameterException"):
            raise InvalidFile(f"The image could not be processed: {code}") from e
        raise
    return "\n".join(b["Text"] for b in response["Blocks"] if b["BlockType"] == "LINE")


def normalize_whitespace(text):
    text = text.replace("\r\n", "\n").replace(" ", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


PAGE_NUMBER_LINE = re.compile(r"^\s*(?:p[áa]g(?:ina)?\.?\s*)?\d{1,4}\s*(?:(?:de|/)\s*\d{1,4})?\s*$", re.IGNORECASE)


def remove_page_furniture(pages):
    """Drops headers and footers: lines repeated on most pages (digits ignored) and lone page numbers."""
    def key(line):
        return re.sub(r"\d+", "#", line.strip().lower())

    repeated = set()
    if len(pages) >= 2:
        counts = {}
        for page in pages:
            for line_key in {key(line) for line in page.split("\n") if line.strip()}:
                counts[line_key] = counts.get(line_key, 0) + 1
        threshold = max(2, -(-len(pages) * 6 // 10))  # on at least 60% of the pages
        repeated = {k for k, n in counts.items() if n >= threshold and len(k) <= 120}

    return [
        "\n".join(line for line in page.split("\n")
                  if key(line) not in repeated and not PAGE_NUMBER_LINE.match(line)).strip()
        for page in pages
    ]


# ---------- pseudonymization ----------

# Order matters: the most specific patterns run first.
PII_PATTERNS = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    # A line break may split an IBAN in a PDF. A group after a break must start with a digit, so a
    # capitalized word on the next line is not taken
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?:(?:[ ]|[ ]?\n(?=\d))?[A-Z0-9]{4}){3,7}"
                        r"(?:(?:[ ]|[ ]?\n(?=\d))?[A-Z0-9]{1,4})?\b")),
    ("CARD", re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")),
    ("ES_ID", re.compile(r"\b[XYZ]?\d{7,8}-?[A-HJ-NP-TV-Z]\b")),
    ("CO_ID", re.compile(
        r"(?i)(?:\bC\.?\s?C\.?|c[ée]dula(?:\s+de\s+ciudadan[íi]a)?)(?:\s+(?:No\.?|n[úu]mero))?\s*:?\s*"
        r"(\d{1,3}(?:\.\d{3}){1,3}|\d{6,10})"
    )),
    # Tax ids ("NIT 900.000.000-0") run before PHONE, which would otherwise take their digits
    ("TAX_ID", re.compile(r"(?i)\bNIT\.?\s*(?:No\.?\s*)?:?\s*(\d{3}\.?\d{3}\.?\d{3}(?:\s*-\s*\d)?)")),
    # Separators may include a line break: PDF text often wraps a number across two lines
    ("PHONE", re.compile(
        r"(?<!\d)(?:\+?(?:34|57)[\s.-]?)?(?:[6-9]\d{2}[\s.-]?\d{3}[\s.-]?\d{3}|3\d{2}[\s.-]?\d{3}[\s.-]?\d{4})(?!\d)"
    )),
]


# ----- person names (local heuristic, no external service) -----
# A name is 2 to 5 capitalized or uppercase words, optionally joined by particles (de, del, de la, y).
# It is only taken where the context says a person is named: after a courtesy title, a party role
# with a colon ("ARRENDATARIO: ...") or a signature label, or before "identificado con", "mayor de
# edad", "con DNI"... A name found once is replaced in the whole document. Names written without
# any of these cues are not detected: the consent notice in the app says so.
_UPPER = "A-ZÁÉÍÓÚÜÑ"
_LOWER = "a-záéíóúüñ"
_NAME_WORD = rf"(?:[{_UPPER}][{_LOWER}]+|[{_UPPER}]{{2,}})"
_PARTICLE = r"(?:de\s+la|de\s+los|de\s+las|del|de|y|DE\s+LA|DE\s+LOS|DEL|DE|Y)"
_NAME = rf"(?P<name>{_NAME_WORD}(?:[ \t]+(?:{_PARTICLE}[ \t]+)?{_NAME_WORD}){{0,4}})"
_TITLE = r"(?i:se[ñn]or(?:it)?a?|sr(?:t)?a?\.|sr\.?|don|do[ñn]a|d\.|d[ñn]a\.)"
_ROLE = (
    r"(?i:arrendador(?:a)?|arrendatari[oa]|emplead(?:or|ora)|trabajador(?:a)?|comprador(?:a)?|vendedor(?:a)?"
    r"|prestatari[oa]|prestamista|fiador(?:a)?|codeudor(?:a)?|deudor(?:a)?|acreedor(?:a)?|contratante"
    r"|contratista|propietari[oa]|inquilin[oa]|consumidor(?:a)?|usuari[oa]|cliente|titular|testigo"
    r"|beneficiari[oa]|c[óo]nyuge|apoderad[oa]|representante(?:\s+legal)?|promitente\s+(?:comprador|vendedor)(?:a)?"
    r"|nombre(?:\s+completo)?|firma(?:do)?|fdo\.?)"
)
_FOLLOWED_BY = (
    r"(?i:\s*,?\s*(?:mayor(?:es)?\s+de\s+edad|identificad[oa]s?|con\s+(?:c[ée]dula|c\.?\s?c\.?|dni|nie|pasaporte)"
    r"|vecin[oa]\s+de|domiciliad[oa]|de\s+nacionalidad|en\s+(?:su\s+)?(?:propio\s+)?nombre|en\s+calidad\s+de"
    r"|c\.?\s?c\.?\s|dni\s|nie\s"
    r"|notari[oa]\b|abogad[oa]\b|letrad[oa]\b|procurador(?:a)?\b))"
)
PERSON_PATTERNS = [
    re.compile(rf"(?<![{_UPPER}{_LOWER}]){_TITLE}[ \t]+{_NAME}"),
    # "Yo, ...", "El suscrito ...", and the notarial "Ante mí, ..."
    re.compile(rf"(?<![{_UPPER}{_LOWER}])(?i:yo|el\s+suscrito|la\s+suscrita|ante\s+m[íi])\s*,?[ \t]+{_NAME}"),
    re.compile(rf"(?<![{_UPPER}{_LOWER}]){_ROLE}[ \t]*:[ \t]*{_NAME}"),
    re.compile(rf"(?<![{_UPPER}{_LOWER}]){_NAME}(?={_FOLLOWED_BY})"),
]
# Words that end a name or show it is not a person: roles, contract terms, companies, places, months
NOT_NAME_WORDS = {
    "el", "la", "los", "las", "parte", "partes", "contrato", "cláusula", "clausula", "artículo", "articulo",
    "arrendador", "arrendadora", "arrendatario", "arrendataria", "empleador", "empleadora", "trabajador",
    "trabajadora", "comprador", "compradora", "vendedor", "vendedora", "prestatario", "prestataria",
    "prestamista", "fiador", "fiadora", "codeudor", "codeudora", "deudor", "deudora", "acreedor", "acreedora",
    "contratante", "contratista", "propietario", "propietaria", "inquilino", "inquilina", "consumidor",
    "consumidora", "usuario", "usuaria", "cliente", "titular", "testigo", "promitente", "representante",
    "legal", "sociedad", "empresa", "compañía", "compania", "inmobiliaria", "constructora", "banco",
    "agencia", "fiduciaria", "corporación", "corporacion", "fundación", "fundacion", "grupo", "entidad",
    "república", "republica", "colombia", "españa", "espana", "bogotá", "bogota", "medellín", "medellin",
    "cali", "barranquilla", "cartagena", "madrid", "barcelona", "valencia", "sevilla", "ciudad", "municipio",
    "notaría", "notaria", "registro", "señor", "señora", "don", "doña", "enero", "febrero", "marzo", "abril",
    "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre", "pesos", "euros",
    "primera", "segunda", "tercera", "cuarta", "quinta", "sexta", "séptima", "octava", "novena", "décima",
    "objeto", "precio", "canon", "plazo", "firma", "nombre", "identificado", "identificada", "mayor", "con",
}
COMPANY_SUFFIX = re.compile(r"^\s*,?\s*(?:S\.?\s?A\.?\s?S\.?|S\.?\s?A\.?|LTDA\.?|S\.?\s?L\.?|S\.?\s?L\.?\s?U\.?|E\.?\s?U\.?)(?![\w])",
                            re.IGNORECASE)


# Capitalized words that start a sentence before the name ("Comparece JUAN PÉREZ, mayor de edad")
LEADING_WORDS = {"que", "entre", "por", "para", "comparece", "comparecen", "reunidos", "conste", "suscriben",
                 "nosotros", "yo", "a", "en", "y", "de", "otra", "una", "presente", "intervienen", "interviene"}


def _clean_name(raw):
    """Skips sentence words before the name and cuts it at the first word that cannot be part of it."""
    words = raw.split()
    while words and (words[0].lower() in LEADING_WORDS or words[0].lower() in NOT_NAME_WORDS):
        words.pop(0)
    kept = []
    for word in words:
        # "la", "los", "las" belong to the name after "de" ("López de la Torre")
        in_particle = word.lower() in {"la", "los", "las"} and kept and kept[-1].lower() == "de"
        if word.lower() in NOT_NAME_WORDS and not in_particle:
            break
        kept.append(word)
    words = kept
    while words and words[-1].lower() in {"de", "del", "y", "la", "los", "las"}:
        words.pop()
    return " ".join(words)


def find_person_names(text):
    """Names of people the document introduces, with how they were found (for the tests)."""
    names = []
    for index, pattern in enumerate(PERSON_PATTERNS):
        for match in pattern.finditer(text):
            if COMPANY_SUFFIX.match(text[match.end("name"):]):
                continue
            name = _clean_name(match.group("name"))
            # A single word is only trusted after a courtesy title ("don Pérez")
            if len(name.split()) >= 2 or (index == 0 and name):
                names.append(name)
    return names


def _name_key(name):
    return " ".join(strip_accents(name).lower().split())


def strip_accents(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


class Pseudonymizer:
    """Replaces personal data with stable tokens such as [EMAIL_1], consistent across pages.

    The token map only lives in memory during this invocation: the report refers to
    tokens, never to the original values. Person names are found with the contextual
    heuristic above, so a name written without any cue can still reach the model.
    """

    def __init__(self):
        self.seen = {label: {} for label, _ in PII_PATTERNS}
        self.seen["PERSON"] = {}

    def apply_pages(self, pages):
        """Names are collected from the whole document first, so a name introduced on page 3
        is also replaced where it appears on page 1 without any cue."""
        names = {}
        for page in pages:
            for name in find_person_names(page):
                names.setdefault(_name_key(name), name)
        # Longest first, so "Juan Pérez Gómez" is replaced before "Juan Pérez"
        patterns = []
        for key in sorted(names, key=len, reverse=True):
            token = self.seen["PERSON"].setdefault(key, f"[PERSON_{len(self.seen['PERSON']) + 1}]")
            words = [re.escape(w) for w in names[key].split()]
            patterns.append((re.compile(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", re.IGNORECASE), token))
        result = []
        for page in pages:
            for pattern, token in patterns:
                page = pattern.sub(token, page)
            result.append(self.apply(page))
        return result

    def apply(self, text):
        for label, pattern in PII_PATTERNS:
            seen = self.seen[label]

            def replace(match, label=label, seen=seen):
                group = 1 if match.re.groups else 0
                value = match.group(group)
                token = seen.setdefault(value, f"[{label}_{len(seen) + 1}]")
                return token if group == 0 else match.group(0).replace(value, token)

            text = pattern.sub(replace, text)
        return text

    def counts(self):
        return {label: len(values) for label, values in self.seen.items() if values}


# ---------- clause segmentation ----------

UNITS = r"(?:PRIMER|SEGUND|TERCER|CUART|QUINT|SEXT|S[ÉE]PTIM|OCTAV|NOVEN)[AO]"
TENS = r"(?:D[ÉE]CIM|VIG[ÉE]SIM|TRIG[ÉE]SIM|CUADRAG[ÉE]SIM)"
# PRIMERA, DÉCIMA, UNDÉCIMA, DÉCIMA TERCERA, DECIMOTERCERA, DECIMOCTAVA, VIGESIMOPRIMERA, TRIGÉSIMA SEGUNDA
ORDINALS = rf"{TENS}[AO]?\s*{UNITS}|{UNITS}|{TENS}[AO]|UND[ÉE]CIM[AO]|DUOD[ÉE]CIM[AO]"
# Formal headings: PRIMERA.  CLÁUSULA 5  CLÁUSULA 5ª.  CLÁUSULA QUINTA:  Artículo 5.
FORMAL_HEADING_RE = re.compile(
    r"^\s*(?:"
    r"(?:CL[ÁA]USULA|ART[ÍI]CULO)\s+(?:\d+(?:\.\d+)*[ºª°]?|[A-ZÁÉÍÓÚÑ]+(?:\s+[A-ZÁÉÍÓÚÑ]+)?)\s*(?:[.:\-–—)]|$)"
    rf"|(?:{ORDINALS})\s*[.:\-–—]"
    r")",
    re.IGNORECASE,
)
# Numbered headings, which are also used for lists inside a clause: 5. Título  5.- Título  5) Título  5.1 Título
NUMBERED_HEADING_RE = re.compile(
    r"^\s*\d{1,2}(?:\.\d{1,2})*[ºª°]?(?:\.-|\.–|\.|-|–|\))?\s+[A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑa-záéíóúñ]")
# Roman numerals (IV. OBJETO), followed by a word of two or more letters. They count only in documents
# without formal headings: elsewhere they number the recitals of the preamble (EXPONEN: I., II.)
ROMAN_HEADING_RE = re.compile(r"^\s*[IVX]{1,5}\s*(?:\.-|\.|-|–|\))\s+[A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑa-záéíóúñ]")
TOP_LEVEL_NUMBER_RE = re.compile(r"^\s*(\d{1,2})[ºª°]?(?:\.-|\.–|\.|-|–|\))?\s")
ROMAN_VALUES = {"I": 1, "V": 5, "X": 10}


def is_heading(line, roman=False):
    return bool(FORMAL_HEADING_RE.match(line) or NUMBERED_HEADING_RE.match(line)
                or roman and ROMAN_HEADING_RE.match(line))


def top_level_number(line):
    """5 for "5. Título" or "V. TÍTULO"; None for "5.1 Título", formal headings and prose."""
    match = TOP_LEVEL_NUMBER_RE.match(line)
    if match:
        return int(match.group(1))
    roman = re.match(r"^\s*([IVX]{1,5})\s*(?:\.-|\.|-|–|\))\s", line)
    if not roman:
        return None
    values = [ROMAN_VALUES[c] for c in roman.group(1)]
    return sum(-v if i + 1 < len(values) and v < values[i + 1] else v for i, v in enumerate(values))


def numbered_structure(lines, roman=False):
    """Lines that number the clauses of a document with no formal headings: the top-level numbers that
    follow 1, 2, 3... in order, each followed by at least a short clause's worth of text. A list inside a
    clause restarts at 1, skips numbers or has short items, so its items are left out, and the clauses
    can be as short as formal ones."""
    heading_positions = [i for i, (_, line) in enumerate(lines) if is_heading(line, roman)]
    expected, structural = None, set()
    for n, position in enumerate(heading_positions):
        line = lines[position][1]
        numbered = NUMBERED_HEADING_RE.match(line) or roman and ROMAN_HEADING_RE.match(line)
        number = top_level_number(line) if numbered else None
        if number is None or not (expected is None and number == 1 or number == expected):
            continue
        end = heading_positions[n + 1] if n + 1 < len(heading_positions) else len(lines)
        if word_count(lines[position:end]) >= MIN_FORMAL_CLAUSE_WORDS:
            structural.add(position)
            expected = number + 1
    return structural


def word_count(lines):
    return sum(len(line.split()) for _, line in lines)


def split_into_clauses(pages):
    """Splits by clause headings, merges short clauses, splits long ones and keeps the start page."""
    lines = [(page_number, line) for page_number, page in enumerate(pages, 1) for line in page.split("\n")]
    # Without formal headings, the 1, 2, 3... (or I, II, III...) sequence of numbered headings is the
    # clause structure
    formal_count = sum(1 for _, line in lines if FORMAL_HEADING_RE.match(line))
    roman = formal_count < MIN_HEADINGS
    heading_count = sum(1 for _, line in lines if is_heading(line, roman))
    if heading_count < MIN_HEADINGS:
        return number_clauses(fallback_blocks(lines))
    structural = numbered_structure(lines, roman) if roman else set()
    if len(structural) < MIN_HEADINGS:
        structural = set()

    segments = []
    for position, (page_number, line) in enumerate(lines):
        if is_heading(line, roman) or not segments:
            heading = line.strip()[:120] if is_heading(line, roman) else "Preamble"
            formal = bool(FORMAL_HEADING_RE.match(line)) or position in structural
            segments.append({"heading": heading, "formal": formal, "lines": []})
        segments[-1]["lines"].append((page_number, line))

    merged, carry = [], []
    for segment in segments:
        segment["lines"] = carry + segment["lines"]
        carry = []
        minimum = MIN_FORMAL_CLAUSE_WORDS if segment["formal"] else MIN_CLAUSE_WORDS
        if word_count(segment["lines"]) < minimum:
            if merged:
                merged[-1]["lines"] += segment["lines"]
            else:
                carry = segment["lines"]  # a short first segment joins the next one
            continue
        merged.append(segment)
    if carry:
        merged.append({"heading": "Preamble", "lines": carry})

    clauses = []
    for segment in merged:
        parts = split_long_segment(segment["lines"])
        for number, part in enumerate(parts, 1):
            heading = segment["heading"] if len(parts) == 1 else f"{segment['heading']} (part {number})"
            clauses.append({"heading": heading, "lines": part})
    return number_clauses(clauses)


def split_long_segment(lines):
    if word_count(lines) <= MAX_CLAUSE_WORDS:
        return [lines]
    parts, current, current_words = [], [], 0
    for page_number, line in lines:
        words = len(line.split())
        if current and current_words + words > MAX_CLAUSE_WORDS:
            parts.append(current)
            current, current_words = [], 0
        if words > MAX_CLAUSE_WORDS:  # one huge line: cut it by words
            tokens = line.split()
            for start in range(0, len(tokens), MAX_CLAUSE_WORDS):
                parts.append([(page_number, " ".join(tokens[start:start + MAX_CLAUSE_WORDS]))])
            continue
        current.append((page_number, line))
        current_words += words
    if current:
        parts.append(current)
    return parts


def fallback_blocks(lines):
    words = [(page_number, word) for page_number, line in lines for word in line.split()]
    if not words:
        return []
    step = FALLBACK_BLOCK_WORDS - FALLBACK_OVERLAP_WORDS
    starts = range(0, max(len(words) - FALLBACK_OVERLAP_WORDS, 1), step)
    return [
        {"heading": f"Block {number}",
         "lines": [(words[start][0], " ".join(w for _, w in words[start:start + FALLBACK_BLOCK_WORDS]))]}
        for number, start in enumerate(starts, 1)
    ]


def number_clauses(clauses):
    result = []
    for clause in clauses:
        text = "\n".join(line for _, line in clause["lines"]).strip()
        if not text:
            continue
        result.append({
            "index": len(result) + 1,
            "heading": clause["heading"],
            "page": clause["lines"][0][0],
            "word_count": len(text.split()),
            "text": text,
        })
    return result
