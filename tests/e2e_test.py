"""End-to-end local test: index-corpus -> extract (segmentation) -> analyze, with fake S3 and Bedrock."""
import hashlib, importlib.util, io, json, os, re, shutil, sys, tempfile, types
import numpy as np
from botocore.exceptions import ClientError

# Usage: python tests/e2e_test.py   (needs boto3, numpy, pypdf and snowballstemmer installed)
W = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))  # repository root
SP = tempfile.mkdtemp(prefix="verifai-e2e-")
os.environ.update(AWS_DEFAULT_REGION="eu-south-2", AWS_REGION="eu-south-2", BUCKET="verifai-auditoria",
                  ANALYSES_TABLE="verifai-analyses", MODEL_ID="eu.test-claude", CORPUS_DIR=f"{SP}/corpus-tmp")
shutil.rmtree(f"{SP}/corpus-tmp", ignore_errors=True)
sys.path.insert(0, f"{W}/shared")
sys.path.insert(0, f"{W}/analyze")  # analyze/app.py imports llm.py

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m

class FakeS3:
    def __init__(self): self.objects = {}
    def _missing(self, op): return ClientError({"Error": {"Code": "NoSuchKey", "Message": "x"}}, op)
    def put_object(self, Bucket, Key, Body, ContentType=None, IfMatch=None, IfNoneMatch=None):
        if IfNoneMatch == "*" and Key in self.objects or IfMatch and self.etag(Key) != IfMatch:
            raise ClientError({"Error": {"Code": "PreconditionFailed", "Message": "x"}}, "PutObject")
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.encode()
    def etag(self, key): return hashlib.md5(self.objects[key]).hexdigest()
    def get_object(self, Bucket, Key):
        if Key not in self.objects: raise self._missing("GetObject")
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": self.etag(Key)}
    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)], "IsTruncated": False}

VOCAB = ["arrendatario", "terminacion", "penalizacion", "abusiva", "consumidor", "trabajador", "salario", "preaviso"]
def fake_vector(text, dims=1024):
    t = text.lower()
    v = np.array([t.count(w) for w in VOCAB] + [0.01] * (dims - len(VOCAB)), dtype=np.float32)
    return (v / np.linalg.norm(v)).tolist()

class FakeBedrock:
    """Embeddings plus a Converse model. citation_style: "ids" (plain ids, older prompt), "quoted" (objects
    with a sentence copied from the source), "bad_quote" (objects with a quote that is not in the source)
    or "free" (baseline without RAG). judge_label answers every item of judge_citations."""
    def __init__(self):
        self.embeds = 0; self.converse_calls = []; self.tools = []
        self.citation_style = "ids"; self.judge_label = "pertinent"
        self.misnumbered_answers = 0  # answers that number clauses by their heading, without clause_start
        self.shifted_answers = 0  # answers with every id one clause off, but the right clause_start
    def invoke_model(self, modelId, body, **kw):
        self.embeds += 1
        return {"body": io.BytesIO(json.dumps({"embedding": fake_vector(json.loads(body)["inputText"])}).encode())}
    def converse(self, **req):
        import re
        self.converse_calls.append(req)
        tool = req["toolConfig"]["tools"][0]["toolSpec"]["name"]
        self.tools.append(tool)
        prompt = req["messages"][0]["content"][0]["text"]
        usage = {"inputTokens": 1000, "outputTokens": 200}
        if tool == "judge_citations":
            judgments = [{"id": i, "label": self.judge_label, "reason": "r"} for i in re.findall(r'<item id="([^"]+)"', prompt)]
            return {"output": {"message": {"content": [{"toolUse": {"name": tool, "input": {"judgments": judgments}}}]}},
                    "stopReason": "tool_use", "usage": {"inputTokens": 300, "outputTokens": 50}}
        texts = dict(re.findall(r'<source id="([^"]+)"[^>]*>\n(.*?)\n</source>', prompt, re.S))
        findings = []
        import html
        misnumber = self.misnumbered_answers > 0
        self.misnumbered_answers -= misnumber
        shift = self.shifted_answers > 0
        self.shifted_answers -= shift
        found = re.findall(r'<clause id="([A-Z]{3})"([^>]*)>\n(.*?)\n</clause>', prompt, re.S)
        codes = [code for code, _, _ in found]
        for position, (code, attributes, text) in enumerate(found):
            ids = re.search(r'sources="([^"]*)"', attributes)
            first = ids.group(1).split(",")[0] if ids and ids.group(1) else ""
            if self.citation_style == "free":
                citations = [{"norm": "Ley 820 de 2003", "article": "Artículo 24", "quote": "con preaviso de tres meses"},
                             {"norm": "Ley 820 de 2003", "article": "999"},
                             {"norm": "Ley 9999 de 2020", "article": "1"}]
            elif not first:
                citations = []
            elif self.citation_style == "ids":
                citations = [first, "INVENTED-99"]
            else:
                quote = " ".join(texts[first].split()[:12]) if self.citation_style == "quoted" else "texto que no aparece en ninguna norma"
                citations = [{"source_id": first, "quote": quote}, {"source_id": "INVENTED-99", "quote": "x"}]
            finding = {"clause_id": code, "clause_start": " ".join(html.unescape(text).split()[:6]),
                       "risk": "high" if "penaliz" in prompt else "low",
                       "category": "abusive_clause", "explanation": "e", "citations": citations}
            if misnumber:  # preamble and PRIMERA both get the first id, and no words to tell them apart
                finding["clause_id"] = codes[max(0, position - 1)]
                del finding["clause_start"]
            elif shift:  # every id is the next clause's, the last one an id that does not exist
                finding["clause_id"] = codes[position + 1] if position + 1 < len(codes) else "ZZZ"
            findings.append(finding)
        return {"output": {"message": {"content": [{"toolUse": {"name": "report_findings", "input": {"findings": findings}}}]}},
                "stopReason": "tool_use", "usage": usage}

class FakeDynamo:
    def __init__(self): self.stages = []
    def update_item(self, **req):
        assert req["ConditionExpression"] == "#status = :processing"
        self.stages.append(req["ExpressionAttributeValues"][":stage"]["S"])

s3, bedrock, dynamo = FakeS3(), FakeBedrock(), FakeDynamo()
import progress
progress._dynamodb = dynamo

# ---- corpus sources ----
ley820 = """LEY 820 DE 2003
Por la cual se expide el régimen de arrendamiento de vivienda urbana.

ARTÍCULO 1o. OBJETO. La presente ley tiene por objeto fijar los criterios que deben servir de base para regular los contratos de arrendamiento de los inmuebles urbanos destinados a vivienda.

ARTÍCULO 5o. DEROGADO. Artículo derogado por la Ley 1234.

ARTÍCULO 24. TERMINACIÓN POR PARTE DEL ARRENDATARIO. Son causales para que el arrendatario pueda pedir unilateralmente la terminación del contrato, con preaviso de tres meses y pago de una indemnización equivalente al precio de tres meses de arrendamiento.
"""
ley1480 = """LEY 1480 DE 2011
ARTÍCULO 42. CONCEPTO Y PROHIBICIÓN. Son cláusulas abusivas aquellas que producen un desequilibrio injustificado en perjuicio del consumidor.
ARTÍCULO 43. CLÁUSULAS ABUSIVAS INEFICACES DE PLENO DERECHO. Son ineficaces de pleno derecho las cláusulas que impongan al consumidor penalización excesiva.
"""
sentencia = " ".join(["La Corte considera que la penalización desproporcionada al arrendatario vulnera el equilibrio contractual."] * 60)
for name, text, meta in [
    ("ley-820-2003", ley820, {"norm": "Ley 820 de 2003", "type": "law", "url": "https://www.secretariasenado.gov.co/ley-820", "derogated_articles": ["5"]}),
    ("ley-1480-2011", ley1480, {"norm": "Ley 1480 de 2011", "type": "law", "url": "https://www.secretariasenado.gov.co/ley-1480"}),
    ("t-123-2020", sentencia, {"norm": "Corte Constitucional, Sentencia T-123 de 2020", "type": "case_law"}),
]:
    s3.objects[f"corpus-source/CO/2026-11/{name}.txt"] = text.encode()
    s3.objects[f"corpus-source/CO/2026-11/{name}.json"] = json.dumps(meta).encode()

ic = load("index_corpus", f"{W}/index-corpus/app.py")
ic.s3, ic.bedrock = s3, bedrock
ctx = types.SimpleNamespace(get_remaining_time_in_millis=lambda: 600_000)
out = ic.lambda_handler({"code": "co", "version": "2026-11", "activate": True}, ctx)
print("INDEX", out)
assert out["chunks"] == 4 + 2 - 0 or out["chunks"] >= 5, out
assert "CO-ley-820-2003-art5" in out["excluded_derogated"]
assert out["embedded_now"] == out["chunks"] and out["activated"]
manifest = json.loads(s3.objects["corpus/manifest.json"])
assert manifest["jurisdictions"]["CO"]["active_version"] == "2026-11" and "ES" in manifest["eu_members"]
chunks = [json.loads(l) for l in s3.objects["corpus/CO/2026-11/chunks.jsonl"].decode().splitlines()]
print("CHUNK IDS", [c["id"] for c in chunks])
idx = np.load(io.BytesIO(s3.objects["corpus/CO/2026-11/index.npy"]))
assert idx.shape == (len(chunks), 1024)
before = bedrock.embeds
out2 = ic.lambda_handler({"code": "CO", "version": "2026-11"}, ctx)
assert bedrock.embeds == before and out2["from_cache"] == out2["chunks"], "cache not used"
try:
    ic.lambda_handler({"code": "ES", "version": "2026-11", "parent": "EU", "activate": True}, ctx); raise SystemExit("should fail")
except ic.SourceNotFound: pass
try:
    ic.lambda_handler({"code": "CO", "version": "2026-11"}, types.SimpleNamespace(get_remaining_time_in_millis=lambda: 1000)); raise SystemExit("should fail")
except ic.TimeBudgetExceeded: pass

# ---- extract segmentation ----
ex = load("extract_app", f"{W}/extract/app.py")
filler = " ".join(["texto"] * 60)
page1 = f"CONTRATO DE ARRENDAMIENTO\nEntre las partes, con cédula de ciudadanía No. 79.123.456 y correo ana@example.com.\nPRIMERA.- OBJETO. {filler}\nSEGUNDA.- Corta."
page2 = f"CLÁUSULA 3. PENALIZACIÓN. Si el arrendatario termina antes pagará 24 meses, conforme al art. 24 de la Ley 820 de 2003. {filler}\n" \
        f"Artículo 4. LARGA. " + "\n".join(" ".join(["palabra"] * 100) for _ in range(10)) + \
        f"\n5. Notificaciones. {filler}\n5.1 Domicilio. {filler}\nel artículo 1602 del Código Civil aplica. {filler}"
p = ex.Pseudonymizer()
pages = [p.apply(ex.normalize_whitespace(x)) for x in (page1, page2)]
assert "79.123.456" not in pages[0] and "ana@example.com" not in pages[0], pages[0][:200]
clauses = ex.split_into_clauses(pages)
for c in clauses: print("CLAUSE", c["index"], c["page"], c["word_count"], "|", c["heading"][:50])
heads = [c["heading"] for c in clauses]
assert any(h.startswith("PRIMERA") for h in heads) and not any(h.startswith("SEGUNDA") for h in heads), "short clause not merged"
assert all(c["word_count"] <= 800 for c in clauses) and any("(part 2)" in h for h in heads)
assert [c for c in clauses if c["heading"].startswith("CLÁUSULA 3")][0]["page"] == 2
assert not any(h.lower().startswith("el artículo 1602") for h in heads), "prose line taken as heading"
blocks = ex.split_into_clauses([" ".join(["libre"] * 1000)])
print("FALLBACK", [(b["heading"], b["word_count"]) for b in blocks])
assert len(blocks) == 3 and all(b["word_count"] <= 400 for b in blocks)

# ---- analyze ----
an = load("analyze_app", f"{W}/analyze/app.py")
llm = an.llm
an.s3, an.bedrock = s3, bedrock
llm._providers[("bedrock", "eu.test-claude")] = llm.BedrockProvider("eu.test-claude", client=bedrock)
s3.objects["processed/abc/text.json"] = json.dumps({"country": "CO", "clauses": clauses}).encode()
EVENT = {"analysis_id": "abc", "bucket": "verifai-auditoria", "processed_key": "processed/abc/text.json"}

def run(overrides=None, analysis_id="abc"):
    event = {**EVENT, "analysis_id": analysis_id}
    if overrides is not None:
        event["overrides"] = overrides
    out = an.lambda_handler(event, None)
    return out, json.loads(s3.objects[out["report_key"]])

def all_citations(report, key="citations"):
    return [c for f in report["findings"] for c in f.get(key, [])]

result, report = run()
print("STAGES", dynamo.stages)
assert dynamo.stages == ["SEARCHING_LAW", "ANALYZING_WITH_AI", "PREPARING_REPORT"], dynamo.stages
print("RESULT", result, "llm_calls", report["usage"]["llm_calls"], "summary", report["summary"])
assert report["usage"]["llm_calls"] == 1, "expected one analysis call per contract"
assert result["corpus_version"] == "CO@2026-11"
assert report["llm_provider"] == "bedrock" and report["model_id"] == "eu.test-claude"
assert report["retrieval_mode"] == "hybrid" and report["pertinence_check"] == "quote+judge"
pen = [f for f in report["findings"] if f["clause_heading"].startswith("CLÁUSULA 3")][0]
print("PENALTY FINDING", json.dumps(pen, ensure_ascii=False))
assert all(c["source_id"] != "INVENTED-99" for c in all_citations(report))
assert not any(k.startswith("_") for f in report["findings"] for k in f), "working fields leaked into the report"
srcs = an.retrieve_sources(clauses[[c["heading"] for c in clauses].index(pen["clause_heading"])]["text"], [an._layer_cache["corpus/CO/2026-11/"]])
print("PENALTY SOURCES", [(s["id"], s["match"], s["cosine"]) for s in srcs])
assert srcs[0]["id"] == "CO-ley-820-2003-art24" and srcs[0]["match"] == "reference"
assert pen["page"] == 2
# The explicit reference always goes to the judge; it answered "pertinent", so the citation stays
art24 = [c for c in pen["citations"] if c["source_id"] == "CO-ley-820-2003-art24"][0]
assert art24["pertinence"] == {"method": "judge", "label": "pertinent", "reason": "r"}, art24
assert report["usage"]["judge"]["llm_calls"] == 1 and bedrock.tools[-1] == "judge_citations"
assert sum(report["pertinence_summary"].values()) == len(all_citations(report))
prompt = [c for c, t in zip(bedrock.converse_calls, bedrock.tools) if t == "report_findings"][-1]["messages"][0]["content"][0]["text"]
assert prompt.count('<source id="CO-ley-820-2003-art24"') == 1, "sources must be deduplicated"

# ---- clause ids: a model that numbers clauses by their heading is retried, never trusted ----
calls = bedrock.tools.count("report_findings")
bedrock.misnumbered_answers = 1
_, report = run()
assert bedrock.tools.count("report_findings") - calls == 2, "misnumbered answer must be retried once"
assert all(f["evaluated"] for f in report["findings"]), "the retry answered every clause"
bedrock.misnumbered_answers = 2  # wrong twice: duplicated c1 is dropped, the last clause has no finding
_, report = run()
assert [f["evaluated"] for f in report["findings"]] == [False] + [True] * (len(clauses) - 2) + [False],     [f["evaluated"] for f in report["findings"]]
assert an.assignment_problems(clauses, [{"clause_id": f"c{c['index']}"} for c in clauses]) == {}
assert an.assignment_problems(clauses, [{"clause_id": an.clause_code(c["index"])} for c in clauses]) == {}
assert an.assignment_problems(clauses, [{"clause_id": "c1"}, {"clause_id": "C1"}, {"clause_id": "c99"}]) ==     {"duplicated": [1], "missing": [c["index"] for c in clauses[1:]], "unknown": ["99"]}
assert an.finding_index({"clause_id": " c7 "}) == 7 and an.finding_index({"clause_index": 4}) == 4
assert an.finding_index({"clause_id": "CLÁUSULA 3"}) is None
prompt = [c for c, t in zip(bedrock.converse_calls, bedrock.tools) if t == "report_findings"][-1]
text = prompt["messages"][0]["content"][0]["text"]
assert f'<clause id="{an.clause_code(1)}"' in text and '<clause id="c1"' not in text and "index=" not in text
assert "not ids" in prompt["system"][0]["text"] and "clause_start" in prompt["system"][0]["text"]
codes = [an.clause_code(i) for i in range(1, 2000)]
assert len(set(codes)) == len(codes) and all(re.fullmatch(r"[A-Z]{3}", c) for c in codes)

# ---- every id one clause off (VIGESIMOCUARTA under the id of VIGESIMOTERCERA): the copied words win ----
calls = bedrock.tools.count("report_findings")
bedrock.shifted_answers = 1
_, report = run()
# The parts of the long clause start alike, so their words cannot fix their shifted ids: one retry
assert bedrock.tools.count("report_findings") - calls == 2
assert all(f["evaluated"] for f in report["findings"]), [f["evaluated"] for f in report["findings"]]
# Clauses with distinct openings: the shift is fixed without a retry, every finding on its own clause
distinct = [c for c in clauses if "(part" not in c["heading"]]
raw = [{"clause_id": an.clause_code(distinct[(i + 1) % len(distinct)]["index"]),
        "clause_start": " ".join(c["text"].split()[:6])} for i, c in enumerate(distinct)]
moved = an.assign_findings(distinct, raw)
assert [f["_index"] for f in raw] == [c["index"] for c in distinct] and len(moved) == len(distinct), (raw, moved)
assert an.assignment_problems(distinct, raw) == {}
# Parts that start alike: the id decides when it is one of them
parts = [c for c in clauses if "(part" in c["heading"]]
same = " ".join(parts[1]["text"].split()[:6])
assert an.clause_by_start(parts, same, parts[1]["index"]) == parts[1]["index"]
assert an.clause_by_start(parts, same, None) is None
# Words that match no clause, or several, fall back to the id
raw = [{"clause_id": an.clause_code(clauses[0]["index"]), "clause_start": "texto que no está en ninguna cláusula"},
       {"clause_id": an.clause_code(clauses[1]["index"]), "clause_start": "de"}]
assert an.assign_findings(clauses, raw) == [] and [f["_index"] for f in raw] == [clauses[0]["index"], clauses[1]["index"]]
raw = [{"clause_id": an.clause_code(clauses[0]["index"]), "clause_start": " ".join(clauses[1]["text"].split()[:6])}]
moved = an.assign_findings(clauses, raw)
assert raw[0]["_index"] == clauses[1]["index"] and moved == [{"id": an.clause_code(clauses[0]["index"]), "to": an.clause_code(clauses[1]["index"])}], (raw, moved)

# ---- pertinence: score above the threshold, judge against, quote not in the source ----
bedrock.citation_style = "quoted"
judge_calls = bedrock.tools.count("judge_citations")
_, report = run({"pertinence_min_cosine": -1})
assert bedrock.tools.count("judge_citations") == judge_calls + 1, "the explicit reference still goes to the judge"
methods = {c["pertinence"]["method"] for c in all_citations(report)}
assert methods == {"score", "judge"}, methods
assert all(c["quote"] for c in all_citations(report))

bedrock.judge_label = "not_pertinent"
_, report = run({"pertinence_min_cosine": 1.01, "run_label": "judge-against"})
assert report["run_label"] == "judge-against"
assert not all_citations(report) and all_citations(report, "discarded_citations"), "judge must discard"
assert all(not f["verified"] for f in report["findings"] if f["risk"] != "none" and f.get("discarded_citations"))
assert report["pertinence_summary"] == {"not_pertinent": len(all_citations(report, "discarded_citations"))}
bedrock.judge_label = "pertinent"

bedrock.citation_style = "bad_quote"
judge_calls = bedrock.tools.count("judge_citations")
_, report = run({"pertinence_min_cosine": 1.01})
assert bedrock.tools.count("judge_citations") == judge_calls, "an invented quote needs no judge"
assert {c["pertinence"]["label"] for c in all_citations(report, "discarded_citations")} == {"quote_not_in_source"}

_, report = run({"pertinence_check": "quote", "pertinence_min_cosine": 1.01})
assert not all_citations(report) and "judge" not in report["usage"]
bedrock.citation_style = "quoted"
_, report = run({"pertinence_check": "off"})
assert "pertinence_summary" not in report and not any("pertinence" in c for c in all_citations(report))
assert not any(k.startswith("_") for f in report["findings"] for k in f)

# ---- retrieval modes ----
for mode in ("vector", "lexical"):
    _, report = run({"retrieval_mode": mode})
    assert report["retrieval_mode"] == mode
    assert {c["match"] for c in all_citations(report)} <= {mode, "reference"}, mode
assert an.top_indices(np.array([0.1, 0.9, 0.5]), 2, 0.0) == [1, 2]

# ---- baseline without RAG ----
bedrock.citation_style = "free"
embeds = bedrock.embeds
_, report = run({"retrieval_mode": "none"}, analysis_id="abc-none-r1")
assert bedrock.embeds == embeds, "no embeddings without retrieval"
assert report["retrieval_mode"] == "none" and report["pertinence_check"] == "not_applicable"
assert report["usage"]["embedding_calls"] == 0 and "judge" not in report["usage"]
prompt = [c for c, t in zip(bedrock.converse_calls, bedrock.tools) if t == "report_findings"][-1]
assert "<sources>" not in prompt["messages"][0]["content"][0]["text"]
assert "No legal sources are provided" in prompt["system"][0]["text"]
checks = [c["corpus_check"] for c in report["findings"][0]["citations"]]
assert checks == ["found_in_corpus", "nonexistent_article", "not_in_corpus"], checks
found = report["findings"][0]["citations"][0]
assert found["source_id"] == "CO-ley-820-2003-art24" and found["quote_in_source"] is True, found
assert all(not f["verified"] for f in report["findings"] if f["risk"] != "none")

# ---- matching free citations against the real corpus names ----
NORMS = ["Código Civil (Ley 57 de 1887)", "Código Sustantivo del Trabajo", "Directiva 2011/83/UE",
         "Directiva 93/13/CEE", "Ley 1480 de 2011 (Estatuto del Consumidor)", "Ley 1564 de 2012 (Código General del Proceso)",
         "Ley 1581 de 2012 (protección de datos personales)", "Ley 29/1994 de Arrendamientos Urbanos (LAU)",
         "Ley 7/1998 de Condiciones Generales de la Contratación", "Ley 820 de 2003 (arrendamiento de vivienda urbana)",
         "Real Decreto Legislativo 1/2007 (TRLGDCU)", "Real Decreto Legislativo 2/2015 (Estatuto de los Trabajadores)",
         "Reglamento (UE) 2016/679 (RGPD)", "Decreto 2364 de 2012 (firma electrónica)"]
for cited, expected in [
    ("Ley 820 de 2003", ["Ley 820 de 2003 (arrendamiento de vivienda urbana)"]),
    ("Estatuto del Consumidor", ["Ley 1480 de 2011 (Estatuto del Consumidor)"]),
    ("Código Civil colombiano", ["Código Civil (Ley 57 de 1887)"]),
    ("Código Sustantivo del Trabajo (CST)", ["Código Sustantivo del Trabajo"]),
    ("Ley 29/1994, de 24 de noviembre, de Arrendamientos Urbanos", ["Ley 29/1994 de Arrendamientos Urbanos (LAU)"]),
    ("Ley General para la Defensa de los Consumidores y Usuarios", ["Real Decreto Legislativo 1/2007 (TRLGDCU)"]),
    ("RGPD", ["Reglamento (UE) 2016/679 (RGPD)"]),
    ("Directiva 93/13/CEE del Consejo", ["Directiva 93/13/CEE"]),
    ("Ley 1328 de 2009", []),
    ("Ley 1581 de 2013", ["Ley 1581 de 2012 (protección de datos personales)"]),  # number wins over a wrong year
]:
    assert an.match_norm(cited, NORMS) == expected, (cited, an.match_norm(cited, NORMS))
# Names of the 2026-12 corpus: dates inside a name are not the norm's number
NORMS_ES = ["Código Civil (Real Decreto de 24 de julio de 1889), libro IV: de las obligaciones y contratos (arts. 1088 a 1976)",
            "Ley 29/1994 de Arrendamientos Urbanos (LAU)", "Ley 5/2019, reguladora de los contratos de crédito inmobiliario (LCCI)",
            "Ley 16/2011 de contratos de crédito al consumo (derogada con efectos de 25 de enero de 2027 por el Real Decreto-ley 44/2026)",
            "Ley de 23 de julio de 1908 sobre nulidad de los contratos de préstamos usurarios (Ley de Represión de la Usura)",
            "Ley Orgánica 3/2018 de Protección de Datos Personales y garantía de los derechos digitales (LOPDGDD)",
            "Código de Comercio (Decreto 410 de 1971)", "Ley 45 de 1990 (intermediación financiera; art. 72: sanción por el cobro de intereses en exceso)"]
for cited, expected in [
    ("Ley 29/1994, de 24 de noviembre, de Arrendamientos Urbanos", [NORMS_ES[1]]),
    ("Código Civil", [NORMS_ES[0]]),
    ("Ley de Represión de la Usura", [NORMS_ES[4]]),
    ("Ley 5/2019", [NORMS_ES[2]]),
    ("Ley Orgánica 3/2018", [NORMS_ES[5]]),
    ("Ley 16/2011", [NORMS_ES[3]]),
    ("Código de Comercio, Decreto 410 de 1971", [NORMS_ES[6]]),
    ("Ley 45 de 1990", [NORMS_ES[7]]),
]:
    assert an.match_norm(cited, NORMS_ES) == expected, (cited, an.match_norm(cited, NORMS_ES))
assert an.normalize_article("Artículo 24.") == "24" and an.normalize_article("art. 1o") == "1"
assert an.normalize_article("5 bis") == "5bis" and an.normalize_article("ÚNICO") == "unico"
assert an.quote_in_source("pago de una indemnizacion equivalente", "...y pago de una indemnización equivalente al precio")
assert not an.quote_in_source("pago de una multa enorme", "y pago de una indemnización equivalente")

# ---- overrides ----
for bad in ({"retrieval_mode": "graph"}, {"llm_provider": "openai"}, {"temperature": 1}):
    try:
        run(bad); raise SystemExit(f"should fail: {bad}")
    except an.InvalidOverrides:
        pass

# ---- CLAUSES_PER_CALL split ----
bedrock.citation_style = "ids"
an.CLAUSES_PER_CALL = 2
n_before = bedrock.tools.count("report_findings")
run()
assert bedrock.tools.count("report_findings") - n_before == -(-len(clauses) // 2)
an.CLAUSES_PER_CALL = 40

# ---- Vertex AI adapters (fake HTTP, no Google account needed) ----
class FakeResponse:
    def __init__(self, status, body): self.status = status; self.data = json.dumps(body).encode()

class FakeHttp:
    def __init__(self, *responses): self.responses = list(responses); self.requests = []
    def request(self, method, url, body, headers):
        self.requests.append((url, json.loads(body)))
        return self.responses.pop(0)

TOOL = an.FINDINGS_TOOL
ARGS = {"findings": [{"clause_index": 1, "risk": "high", "category": "abusive_clause", "explanation": "e", "citations": []}]}
os.environ.update(VERTEX_PROJECT="verifai-test", VERTEX_LOCATION="eu", VERTEX_MAX_ATTEMPTS="2")
llm.time.sleep = lambda seconds: None

http = FakeHttp(FakeResponse(429, {"error": "quota"}), FakeResponse(200, {
    "candidates": [{"content": {"parts": [{"functionCall": {"name": "report_findings", "args": ARGS}}]}, "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 120, "thoughtsTokenCount": 30}}))
gemini = llm.VertexProvider("google/gemini-3.8-flash", http=http)
res = gemini.call("sys", "prompt", TOOL, 1000)
assert res.tool_input == ARGS and not res.truncated and res.usage["output_tokens"] == 150, res
url, body = http.requests[-1]
assert len(http.requests) == 2, "429 must be retried"
assert url == "https://aiplatform.eu.rep.googleapis.com/v1/projects/verifai-test/locations/eu/publishers/google/models/gemini-3.8-flash:generateContent", url
assert body["toolConfig"]["functionCallingConfig"]["mode"] == "ANY"
assert body["tools"][0]["functionDeclarations"][0]["parameters"]["type"] == "OBJECT"
assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}, "thinking is limited by default"
for level, expected in (("high", {"thinkingConfig": {"thinkingLevel": "high"}}),
                        ("1024", {"thinkingConfig": {"thinkingBudget": 1024}}), ("default", {})):
    os.environ["VERTEX_THINKING_LEVEL"] = level
    assert llm.VertexProvider("google/gemini-3.8-flash", http=FakeHttp()).thinking_config() == expected, level
os.environ["VERTEX_THINKING_LEVEL"] = "extreme"
try:
    llm.VertexProvider("google/gemini-3.8-flash", http=FakeHttp()).thinking_config(); raise SystemExit("bad level accepted")
except llm.ProviderConfigError:
    pass
del os.environ["VERTEX_THINKING_LEVEL"]

http = FakeHttp(FakeResponse(200, {"content": [{"type": "tool_use", "name": "report_findings", "input": ARGS}],
                                   "stop_reason": "max_tokens", "usage": {"input_tokens": 10, "output_tokens": 5}}))
os.environ["VERTEX_LOCATION"] = "europe-west1"
claude = llm.VertexProvider("anthropic/claude-sonnet-4-6", http=http)
res = claude.call("sys", "prompt", TOOL, 1000)
url, body = http.requests[-1]
assert url.startswith("https://europe-west1-aiplatform.googleapis.com/") and url.endswith("claude-sonnet-4-6:rawPredict"), url
assert body["anthropic_version"] == "vertex-2023-10-16" and body["tool_choice"] == {"type": "tool", "name": "report_findings"}
assert res.truncated and res.tool_input == ARGS

http = FakeHttp(FakeResponse(200, {"choices": [{"finish_reason": "stop", "message": {"tool_calls": [
    {"function": {"name": "report_findings", "arguments": json.dumps(ARGS)}}]}}], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}))
mistral = llm.VertexProvider("mistralai/mistral-medium-3", http=http)
res = mistral.call("sys", "prompt", TOOL, 1000)
url, body = http.requests[-1]
assert url.endswith("/endpoints/openapi/chat/completions") and body["model"] == "mistralai/mistral-medium-3"
assert res.tool_input == ARGS and res.usage["input_tokens"] == 7

http = FakeHttp(FakeResponse(400, {"error": "bad"}))
try:
    llm.VertexProvider("google/gemini-3.8-flash", http=http).call("s", "p", TOOL, 10); raise SystemExit("should fail")
except llm.ProviderCallError:
    pass
for location in ("us-central1", "global"):
    os.environ["VERTEX_LOCATION"] = location
    try:
        llm.VertexProvider("google/gemini-3.8-flash", http=FakeHttp()); raise SystemExit("non-EU location accepted")
    except llm.ProviderConfigError:
        pass
os.environ["VERTEX_LOCATION"] = "eu"

# ---- Weighted rank fusion (RRF_VECTOR_WEIGHT) ----
import lexical as lexical_module
assert lexical_module.reciprocal_rank_fusion([[1, 2], [2, 3]]) == [2, 1, 3], "equal weights are unchanged"
# The weight decides between a source found only by meaning (1) and one found only by words (2)
assert lexical_module.reciprocal_rank_fusion([[1], [2]], weights=[2.0, 1.0]) == [1, 2]
assert lexical_module.reciprocal_rank_fusion([[1], [2]], weights=[1.0, 2.0]) == [2, 1]

# ---- Prompt rules for recommendations (adhesion contracts) and consistent risk ----
for prompt in (an.SYSTEM_PROMPT, an.SYSTEM_PROMPT_NO_RAG):
    assert "should negotiate" not in prompt, "medium risk must not tell the signer to negotiate"
    assert "adhesion" in prompt and "same risk" in prompt

# ---- Sampling temperature (LLM_TEMPERATURE) and call logging ----
import contextlib
GEMINI_OK = {"candidates": [{"content": {"parts": [{"functionCall": {"name": "report_findings", "args": ARGS}}]},
                             "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 3}}
CLAUDE_OK = {"content": [{"type": "tool_use", "name": "report_findings", "input": ARGS}], "stop_reason": "end_turn",
             "usage": {"input_tokens": 1, "output_tokens": 1}}
OPENAI_OK = {"choices": [{"finish_reason": "stop", "message": {"tool_calls": [
    {"function": {"name": "report_findings", "arguments": json.dumps(ARGS)}}]}}], "usage": {}}

def vertex_body(model, response, temperature):
    """Request body that the Vertex adapter sends for `model` with LLM_TEMPERATURE set to `temperature`."""
    os.environ.pop("LLM_TEMPERATURE", None)
    if temperature is not None:
        os.environ["LLM_TEMPERATURE"] = temperature
    fake = FakeHttp(FakeResponse(200, response))
    llm.VertexProvider(model, http=fake).call("s", "p", TOOL, 10)
    return fake.requests[-1][1]

# Unset: nothing is sent, so each model keeps its own default (Gemini 3 recommends its default of 1.0)
assert "temperature" not in vertex_body("google/gemini-3.8-flash", GEMINI_OK, None)["generationConfig"]
assert "temperature" not in vertex_body("anthropic/claude-sonnet-4-6", CLAUDE_OK, None)
assert "temperature" not in vertex_body("mistralai/mistral-medium-3", OPENAI_OK, "default")
# Set: every API receives it as a number
assert vertex_body("google/gemini-3.8-flash", GEMINI_OK, "0")["generationConfig"]["temperature"] == 0.0
assert vertex_body("anthropic/claude-sonnet-4-6", CLAUDE_OK, "0.2")["temperature"] == 0.2
assert vertex_body("mistralai/mistral-medium-3", OPENAI_OK, "0")["temperature"] == 0.0
for bad in ("hot", "-1", "2.5"):
    os.environ["LLM_TEMPERATURE"] = bad
    try:
        llm.temperature_setting(); raise SystemExit(f"bad temperature {bad!r} accepted")
    except llm.ProviderConfigError:
        pass

class RecordingBedrock:
    def __init__(self): self.requests = []
    def converse(self, **request):
        self.requests.append(request)
        return {"output": {"message": {"content": [{"toolUse": {"name": "report_findings", "input": ARGS}}]}},
                "stopReason": "tool_use", "usage": {"inputTokens": 1, "outputTokens": 1}}
for value, expected in ((None, None), ("0", 0.0)):
    os.environ.pop("LLM_TEMPERATURE", None)
    if value is not None:
        os.environ["LLM_TEMPERATURE"] = value
    fake_bedrock = RecordingBedrock()
    llm.BedrockProvider("eu.test-claude", client=fake_bedrock).call("s", "p", TOOL, 10)
    assert fake_bedrock.requests[-1]["inferenceConfig"].get("temperature") == expected, value
os.environ.pop("LLM_TEMPERATURE", None)

# A retried Vertex call is logged with its status and wait, never with the response body (it may echo the prompt)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    llm.VertexProvider("google/gemini-3.8-flash", http=FakeHttp(
        FakeResponse(429, {"error": "quota echo of the contract text"}), FakeResponse(200, GEMINI_OK))).call("s", "p", TOOL, 10)
retries = [json.loads(line) for line in out.getvalue().splitlines() if '"llm_retry"' in line]
assert len(retries) == 1 and retries[0]["status"] == 429 and retries[0]["attempt"] == 1 and "wait_seconds" in retries[0], out.getvalue()
assert "contract text" not in out.getvalue()

# A whole analysis through Vertex, chosen with an override, Gemini answering in the model's own words
llm._providers[("vertex", "google/gemini-3.8-flash")] = gemini
gemini._http = FakeHttp(*[FakeResponse(200, {"candidates": [{"content": {"parts": [{"functionCall": {
    "name": "report_findings", "args": {"findings": [{"clause_index": c["index"], "risk": "low", "category": "informational",
                                                      "explanation": "e", "citations": []} for c in clauses]}}}]},
    "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1}})])
os.environ["LLM_TEMPERATURE"] = "0"
out = io.StringIO()
with contextlib.redirect_stdout(out):
    _, report = run({"llm_provider": "vertex", "model": "google/gemini-3.8-flash", "retrieval_mode": "none"})
os.environ.pop("LLM_TEMPERATURE")
assert report["llm_provider"] == "vertex" and report["model_id"] == "google/gemini-3.8-flash"
assert all(f["evaluated"] for f in report["findings"])
assert report["temperature"] == 0.0, report.get("temperature")
assert report["top_k_national"] == an.TOP_K_NATIONAL and report["rrf_vector_weight"] == 1.0
# Every model call is logged with its purpose, duration and tokens (no contract text)
calls = [json.loads(line) for line in out.getvalue().splitlines() if '"llm_call"' in line]
assert calls and all(c["purpose"] == "analysis" and c["seconds"] >= 0 and "input_tokens" in c for c in calls), calls
print("ALL END-TO-END TESTS PASSED")
