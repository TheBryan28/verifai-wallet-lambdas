"""Pseudonymization of extract, names included, without AWS.

Usage: python tests/pseudonymization_test.py   (needs boto3 and pypdf installed)
"""
import importlib.util
import os
import sys
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
os.environ.update(AWS_DEFAULT_REGION="eu-south-2", AWS_REGION="eu-south-2", ANALYSES_TABLE="verifai-analyses")
sys.path.insert(0, os.path.join(ROOT, "shared"))
spec = importlib.util.spec_from_file_location("extract_app", os.path.join(ROOT, "extract", "app.py"))
extract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(extract)

failures = []


def check(name, condition, detail=""):
    print(f"{'OK ' if condition else 'BAD'} {name} {detail}")
    if not condition:
        failures.append(name)


def pseudonymize(*pages):
    p = extract.Pseudonymizer()
    return p.apply_pages(list(pages)), p


# Names that must be replaced
POSITIVE = [
    ("Colombian opening", "Entre los suscritos JUAN CARLOS PÉREZ GÓMEZ, mayor de edad, identificado con C.C. 1.234.567",
     "JUAN CARLOS PÉREZ GÓMEZ"),
    ("courtesy title", "Comparece la señora María Fernanda López de la Torre como arrendataria", "María Fernanda López de la Torre"),
    ("Spanish opening", "De una parte, D. Antonio García Martínez, con DNI 12345678Z", "Antonio García Martínez"),
    ("role with colon", "ARRENDATARIO: LUISA FERNANDA RÍOS\nARRENDADOR: INMOBILIARIA LOS ANDES S.A.S.", "LUISA FERNANDA RÍOS"),
    ("signature block", "Firma: ______________\nNombre: Pedro Pablo Ramírez", "Pedro Pablo Ramírez"),
    ("I, the undersigned", "Yo, Carlos Andrés Mejía, declaro que", "Carlos Andrés Mejía"),
    ("single surname after title", "El señor Pérez pagará el canon", "Pérez"),
    ("notarial formula", "Ante mí, Ernesto Valcárcel Ibáñez, Notario del Ilustre Colegio de Madrid", "Ernesto Valcárcel Ibáñez"),
    ("name before profession", "Interviene Rosa Elvira Cano Duque, abogada en ejercicio", "Rosa Elvira Cano Duque"),
]
for name, text, person in POSITIVE:
    (out,), p = pseudonymize(text)
    leftovers = [w for w in person.split() if len(w) > 3 and w in out]
    check(f"name: {name}", not leftovers and "[PERSON_1]" in out, f"-> {out!r}")

# Text that must stay as it is
NEGATIVE = [
    ("roles", "EL ARRENDATARIO, identificado como aparece al pie de su firma, pagará a EL ARRENDADOR"),
    ("company", "ARRENDADOR: INMOBILIARIA LOS ANDES S.A.S., NIT 900.123.456-7"),
    ("clause heading", "CLÁUSULA PRIMERA. OBJETO. El arrendador entrega el inmueble"),
    ("place and date", "En Bogotá D.C., a 5 de marzo de 2026, comparecen las partes"),
    ("country", "República de Colombia, Ministerio de Vivienda"),
    ("notarial terms", "Inscrita en el Colegio Notarial de Madrid. El Notario autoriza la escritura"),
]
for name, text in NEGATIVE:
    (out,), p = pseudonymize(text)
    check(f"no false name: {name}", "[PERSON_" not in out, f"-> {out!r}")

# Company stays, its role line too, and the NIT is still pseudonymized
(out,), _ = pseudonymize("ARRENDADOR: INMOBILIARIA LOS ANDES S.A.S., NIT 900.123.456-7")
check("company kept, NIT replaced", "INMOBILIARIA LOS ANDES" in out and "[TAX_ID_1]" in out, out)

# A name introduced on page 2 is also replaced on page 1, with the same token, whatever its case
pages, p = pseudonymize("El inmueble lo habitará Juan Carlos Pérez Gómez con su familia.",
                        "ARRENDATARIO: JUAN CARLOS PÉREZ GÓMEZ, mayor de edad")
check("propagated to page 1", "Juan Carlos Pérez Gómez" not in pages[0] and "[PERSON_1]" in pages[0], pages[0])
check("same token on both pages", "[PERSON_1]" in pages[1] and "[PERSON_2]" not in " ".join(pages), pages[1])
check("counts include PERSON", p.counts().get("PERSON") == 1, str(p.counts()))

# The ID number after the name is still replaced by its own pattern
(out,), _ = pseudonymize("ANA MARÍA SUÁREZ, identificada con cédula de ciudadanía No. 52.345.678 de Bogotá")
check("name and cédula", "[PERSON_1]" in out and "[CO_ID_1]" in out and "52.345.678" not in out, out)

# An IBAN split by a line break is replaced whole, and a capitalized word on the next line is kept
(out,), _ = pseudonymize("cuenta de cargo IBAN ES91 2100 0418 4502\n0005 1332. En adelante, el Socio.")
check("IBAN across a line break", "[IBAN_1]" in out and "1332" not in out and "0005" not in out, repr(out))
(out,), _ = pseudonymize("IBAN ES91 2100 0418 4502 0005 1332\nCLAUSULAS")
check("IBAN keeps the next line", "[IBAN_1]" in out and "CLAUSULAS" in out, repr(out))

# The contract used by the end-to-end test keeps its clause structure
fixture = os.path.join(ROOT, "tests", "fixtures", "contrato-arrendamiento-prueba.pdf")
with open(fixture, "rb") as f:
    raw_pages = extract.extract_pdf(f.read())
pages = extract.remove_page_furniture([extract.normalize_whitespace(page) for page in raw_pages])
pseudonymized, p = pseudonymize(*pages)
clauses = extract.split_into_clauses(pseudonymized)
check("fixture still splits into clauses", len(clauses) >= 10, f"clauses={len(clauses)} replacements={p.counts()}")
print("    fixture replacements:", p.counts(), "names:", sorted(p.seen["PERSON"]))

print(f"\n{'ALL PASSED' if not failures else 'FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
