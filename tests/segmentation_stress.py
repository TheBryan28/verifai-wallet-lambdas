"""Segmentation stress test: synthetic contracts in many heading styles, with known clause boundaries.

For each style it builds a contract (preamble + N clauses, bodies with inner lists), runs
extract.split_into_clauses on its text and reports:
  found     clauses whose heading starts a segment (boundary recall)
  merged    clauses whose heading ended up inside another segment (missed boundary)
  extra     segments that start where no clause starts (spurious split; parts of long clauses excluded)
A style passes when found == N and extra == 0. Styles in KNOWN_LIMITS are reported as LIMIT, not as
failures: no heading pattern can find them, and extract falls back to fixed-size blocks.

  py -I tests/segmentation_stress.py [--show STYLE]
"""
import importlib.util
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ANALYSES_TABLE", "x")
os.environ.setdefault("AWS_REGION", "eu-south-2")
sys.path.insert(0, os.path.join(ROOT, "shared"))
spec = importlib.util.spec_from_file_location("extract_app", os.path.join(ROOT, "extract", "app.py"))
extract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(extract)

FEM = ["PRIMERA", "SEGUNDA", "TERCERA", "CUARTA", "QUINTA", "SEXTA", "SÉPTIMA", "OCTAVA", "NOVENA", "DÉCIMA",
       "UNDÉCIMA", "DUODÉCIMA", "DECIMOTERCERA", "DECIMOCUARTA", "DECIMOQUINTA", "DECIMOSEXTA", "DECIMOSÉPTIMA",
       "DECIMOCTAVA", "DECIMONOVENA", "VIGÉSIMA", "VIGESIMOPRIMERA", "VIGESIMOSEGUNDA", "VIGESIMOTERCERA",
       "VIGESIMOCUARTA", "VIGESIMOQUINTA", "VIGESIMOSEXTA", "VIGESIMOSÉPTIMA", "VIGESIMOCTAVA", "VIGESIMONOVENA",
       "TRIGÉSIMA", "TRIGÉSIMA PRIMERA", "TRIGÉSIMA SEGUNDA"]
FEM_SPACED = FEM[:12] + ["DÉCIMA TERCERA", "DÉCIMA CUARTA", "DÉCIMA QUINTA", "DÉCIMA SEXTA", "DÉCIMA SÉPTIMA",
                         "DÉCIMA OCTAVA", "DÉCIMA NOVENA", "VIGÉSIMA", "VIGÉSIMA PRIMERA", "VIGÉSIMA SEGUNDA"]
MASC = ["PRIMERO", "SEGUNDO", "TERCERO", "CUARTO", "QUINTO", "SEXTO", "SÉPTIMO", "OCTAVO", "NOVENO", "DÉCIMO",
        "UNDÉCIMO", "DUODÉCIMO"]
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]
TITLES = ["Objeto", "Duración", "Precio", "Forma de pago", "Garantías", "Obligaciones del arrendador",
          "Obligaciones del arrendatario", "Penalidades", "Terminación", "Cesión", "Datos personales",
          "Notificaciones", "Ley aplicable", "Jurisdicción", "Confidencialidad", "Fuerza mayor", "Seguros",
          "Mantenimiento", "Subcontratación", "Propiedad intelectual", "Auditoría", "Anexos", "Impuestos",
          "Comunicaciones", "Integridad", "Modificaciones", "Renuncias", "Nulidad parcial", "Idioma",
          "Firma electrónica", "Copias", "Vigencia"]

BODY = ("La parte obligada cumplirá lo pactado en esta cláusula conforme a la buena fe y a los usos del "
        "comercio, y responderá de los daños que cause su incumplimiento dentro de los límites legales. "
        "Cualquier modificación deberá constar por escrito y firmarse por ambas partes.")
LIST_BODY = BODY + "\nEn particular:\na) pagar puntualmente;\nb) conservar el bien;\n1. Avisar de las averías.\n2. Permitir las visitas."
PREAMBLE = ("CONTRATO DE PRUEBA\nEn Madrid, a 1 de enero de 2026, comparecen de una parte la empresa y de otra "
            "la persona contratante, mayores de edad, con domicilio en la ciudad indicada en el encabezamiento, que se "
            "reconocen capacidad suficiente para obligarse y que, tras haber leído y entendido las condiciones, "
            "acuerdan el presente contrato con arreglo a las siguientes\n"
            "CLÁUSULAS")


def styles():
    """name -> (list of heading strings, how a heading and its body are joined, body)."""
    t = TITLES
    yield "ordinal-dash (CO)", [f"{FEM[i]}.- {t[i].upper()}." for i in range(12)], "\n", BODY
    yield "clausula-ordinal-colon", [f"CLÁUSULA {FEM[i]}: {t[i].upper()}" for i in range(12)], "\n", BODY
    yield "clausula-number", [f"Cláusula {i + 1}. {t[i]}" for i in range(12)], "\n", BODY
    yield "number-dot-upper", [f"{i + 1}. {t[i].upper()}" for i in range(12)], "\n", BODY
    yield "number-dash", [f"{i + 1}.- {t[i]}" for i in range(12)], "\n", BODY
    yield "articulo-number", [f"ARTÍCULO {i + 1}. {t[i].upper()}" for i in range(12)], "\n", BODY
    yield "roman", [f"{ROMAN[i]}. {t[i].upper()}" for i in range(12)], "\n", BODY
    yield "masculine-ordinal (ES)", [f"{MASC[i]}.- {t[i]}." for i in range(12)], "\n", BODY
    yield "titlecase-ordinal", [f"{FEM[i].capitalize()}.- {t[i]}." for i in range(12)], "\n", BODY
    yield "clausula-1a", [f"CLÁUSULA {i + 1}ª. {t[i].upper()}" for i in range(12)], "\n", BODY
    yield "bare-ordinals-32 (compound)", [f"{FEM[i]}. {t[i].upper()}." for i in range(32)], " ", BODY
    yield "bare-ordinals-22 (spaced)", [f"{FEM_SPACED[i]}. {t[i].upper()}." for i in range(22)], " ", BODY
    yield "clausula-ordinal-32", [f"CLÁUSULA {FEM[i]}. {t[i].upper()}." for i in range(32)], " ", BODY
    yield "title-only", [t[i].upper() for i in range(12)], "\n", BODY
    yield "inner-lists", [f"{FEM[i]}.- {t[i].upper()}." for i in range(12)], "\n", LIST_BODY
    yield "numbered + inner numbered lists", [f"{i + 1}. {t[i].upper()}" for i in range(12)], "\n", LIST_BODY
    yield "numbered short + inner numbered lists", [f"{i + 1}. {t[i].upper()}" for i in range(12)], "\n", \
        "Las partes cumplirán esta cláusula de buena fe.\n1. Avisar de las averías.\n2. Permitir las visitas."
    yield "numbered + subclauses 1.1", [f"{i + 1}. {t[i].upper()}" for i in range(12)], "\n", \
        BODY + "\n1.1 Primer apartado con su propio contenido breve.\n1.2 Segundo apartado también breve."
    yield "heading-inline (lost line breaks)", [f"{FEM[i]}.- {t[i].upper()}." for i in range(12)], " ", BODY


KNOWN_LIMITS = {"title-only", "heading-inline (lost line breaks)", "numbered short + inner numbered lists"}


def build(headings, joiner, body, inline=False):
    parts = [PREAMBLE]
    for heading in headings:
        parts.append(f"{heading}{joiner}{body}")
    if inline:  # PDF text where clauses follow each other on the same line
        return " ".join(p.replace("\n", " ") for p in parts)
    return "\n".join(parts)


def norm(text):
    return re.sub(r"\s+", " ", text).strip()


def evaluate(headings, clauses):
    starts = [norm(c["text"])[:60] for c in clauses]
    found = merged = 0
    for heading in headings:
        h = norm(heading)[:30]
        if any(s.startswith(h) for s in starts):
            found += 1
        elif any(h in norm(c["text"]) for c in clauses):
            merged += 1
    gold = [norm(h)[:30] for h in headings]
    extra = sum(1 for c, s in zip(clauses, starts)
                if c["heading"] != "Preamble" and "(part" not in c["heading"] and not any(s.startswith(g) for g in gold))
    return found, merged, extra


def main():
    show = sys.argv[sys.argv.index("--show") + 1] if "--show" in sys.argv else None
    failures = 0
    print(f"{'style':<36} {'N':>3} {'segs':>4} {'found':>5} {'merged':>6} {'extra':>5}  result")
    for name, headings, joiner, body in styles():
        text = build(headings, joiner, body, inline=name.startswith("heading-inline"))
        clauses = extract.split_into_clauses([text])
        found, merged, extra = evaluate(headings, clauses)
        ok = found == len(headings) and extra == 0
        status = "OK" if ok else ("LIMIT" if name in KNOWN_LIMITS else "FAIL")
        failures += status == "FAIL"
        print(f"{name:<36} {len(headings):>3} {len(clauses):>4} {found:>5} {merged:>6} {extra:>5}  {status}")
        if show and show in name:
            for c in clauses:
                print("    ", c["index"], c["word_count"], "|", c["heading"][:70])
    print(f"\n{failures} style(s) failing")
    return failures


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
