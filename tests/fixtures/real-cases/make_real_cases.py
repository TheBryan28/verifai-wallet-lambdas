"""Builds fictitious contracts whose problematic clauses reproduce clauses that a court or regulator actually ruled on.

The expected label of each clause comes from the cited decision (positives) or is a standard, lawful clause
(negatives, to measure false positives). Parties and data are invented. Run: python make_real_cases.py
The answer key is written to answer_key.json.
"""
import json
import os

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

OUT = os.path.dirname(os.path.abspath(__file__))
NOTE = "DOCUMENTO FICTICIO PARA PRUEBAS - SIN VALIDEZ LEGAL - PARTES Y DATOS INVENTADOS"
A, V = "ABUSIVA", "VÁLIDA"

CONTRACTS = {
    "co-promesa-compraventa-vivienda.pdf": {
        "country": "CO",
        "title": "PROMESA DE COMPRAVENTA DE VIVIENDA SOBRE PLANOS",
        "parties": "Entre CONSTRUCTORA EJEMPLO S.A.S., en adelante LA PROMITENTE VENDEDORA, y Luis Inventado Pérez, "
                   "en adelante EL PROMITENTE COMPRADOR, consumidor final, se celebra la presente promesa de "
                   "compraventa, sujeta a la Ley 1480 de 2011.",
        "clauses": [
            ("PRIMERA.- OBJETO.", "LA PROMITENTE VENDEDORA se obliga a transferir el apartamento 000 del proyecto "
             "Torres Ejemplo, con un área privada aproximada de 60 m², según los planos aprobados en la licencia de "
             "construcción, y EL PROMITENTE COMPRADOR se obliga a adquirirlo.", V, "Cláusula de objeto habitual."),
            ("SEGUNDA.- PRECIO Y FORMA DE PAGO.", "El precio es de doscientos millones de pesos ($200.000.000), "
             "pagaderos con una cuota inicial del 30 % en doce cuotas mensuales y el saldo con crédito hipotecario "
             "al momento de la escrituración.", V, "Precio y forma de pago determinados."),
            ("TERCERA.- ENTREGA.", "La entrega material del inmueble se realizará a más tardar el 30 de junio de 2028, "
             "previa firma de la escritura pública y del acta de entrega.", V, "Plazo cierto de entrega."),
            ("CUARTA.- INFORMACIÓN.", "LA PROMITENTE VENDEDORA informará por escrito cualquier modificación de los "
             "planos y entregará al comprador copia de la licencia de construcción y del reglamento de propiedad "
             "horizontal.", V, "Deber de información (Ley 1480 art. 23)."),
            ("QUINTA.- CLÁUSULA PENAL A CARGO DEL COMPRADOR.", "Si EL PROMITENTE COMPRADOR incumple cualquiera de sus "
             "obligaciones o desiste del negocio, pagará a título de pena una suma equivalente al treinta por ciento "
             "(30 %) del valor total del contrato, que LA PROMITENTE VENDEDORA descontará de las sumas recibidas.", A,
             "SIC, Delegatura para Asuntos Jurisdiccionales, rad. 24-306885 (2025): pena del 30 % declarada abusiva."),
            ("SEXTA.- RESPONSABILIDAD POR RETRASO EN LA ENTREGA.", "En caso de retraso en la entrega, la "
             "responsabilidad de LA PROMITENTE VENDEDORA se limitará a reconocer intereses a la tasa bancaria "
             "corriente sobre las sumas recibidas, sin ninguna otra indemnización.", A,
             "SIC rad. 24-306885: limitación de la responsabilidad de la constructora, desequilibrio injustificado."),
            ("SÉPTIMA.- RETRACTO DE LA VENDEDORA.", "LA PROMITENTE VENDEDORA podrá desistir de la promesa en cualquier "
             "momento antes de la escrituración, sin penalidad, devolviendo únicamente las sumas recibidas sin "
             "intereses.", A, "SIC rad. 24-306885: facultad unilateral de la vendedora sin contraprestación."),
            ("OCTAVA.- DESISTIMIENTO EN EL ENCARGO FIDUCIARIO.", "Si EL PROMITENTE COMPRADOR desiste de su "
             "vinculación al encargo fiduciario del proyecto, autoriza a la fiduciaria a descontar el veinte por "
             "ciento (20 %) del valor de la unidad como penalidad antes de restituir los aportes.", A,
             "SIC rad. 24-378660 (2026): penalidad del 20 % en contrato fiduciario inmobiliario declarada abusiva."),
            ("NOVENA.- GASTOS DE ESCRITURACIÓN.", "Los gastos notariales de la escritura se pagarán por partes iguales "
             "y los de registro y beneficencia correrán a cargo de EL PROMITENTE COMPRADOR, conforme a la práctica "
             "habitual.", V, "Reparto habitual de gastos."),
            ("DÉCIMA.- GARANTÍA.", "LA PROMITENTE VENDEDORA responde por la estabilidad de la obra durante diez (10) "
             "años y por los acabados durante un (1) año desde la entrega, conforme a la Ley 1480 de 2011.", V,
             "Garantía legal respetada."),
            ("UNDÉCIMA.- NOTIFICACIONES.", "Las partes recibirán notificaciones en las direcciones físicas y "
             "electrónicas indicadas al final de este documento.", V, "Cláusula habitual."),
        ],
    },
    "co-servicios-turisticos.pdf": {
        "country": "CO",
        "title": "CONTRATO DE PRESTACIÓN DE SERVICIOS TURÍSTICOS",
        "parties": "Entre AGENCIA DE VIAJES PRUEBA S.A.S., en adelante LA AGENCIA, y María Inventada Gómez, en "
                   "adelante EL VIAJERO, consumidor final, se celebra el presente contrato, sujeto a la Ley 1480 de "
                   "2011.",
        "clauses": [
            ("PRIMERA.- OBJETO.", "LA AGENCIA organizará un plan turístico de siete (7) noches a Cartagena, con "
             "alojamiento, desayunos y traslados, según el itinerario anexo.", V, "Objeto determinado."),
            ("SEGUNDA.- PRECIO.", "El precio total del plan es de seis millones de pesos ($6.000.000), pagaderos en "
             "tres cuotas antes del viaje.", V, "Precio determinado."),
            ("TERCERA.- INFORMACIÓN DEL SERVICIO.", "LA AGENCIA informará al viajero el nombre del hotel, la "
             "aerolínea y las condiciones de cada servicio antes del primer pago.", V, "Deber de información."),
            ("CUARTA.- INCUMPLIMIENTO DEL VIAJERO.", "Si EL VIAJERO se retrasa en cualquiera de los pagos, LA AGENCIA "
             "podrá a su elección dar por terminado el contrato o exigir su cumplimiento y, en ambos casos, "
             "conservará la totalidad de las sumas pagadas y podrá reclamar perjuicios adicionales.", A,
             "SIC, Sentencia 6639 (2026): cláusula que permitía retener los pagos y reclamar perjuicios, declarada "
             "abusiva."),
            ("QUINTA.- CAMBIOS DEL ITINERARIO.", "LA AGENCIA podrá modificar unilateralmente fechas, hoteles y "
             "servicios sin previo aviso y sin que el viajero tenga derecho a reembolso ni compensación.", A,
             "Ley 1480 art. 43 núm. 2: modificación unilateral sin derecho del consumidor."),
            ("SEXTA.- RETRACTO.", "EL VIAJERO podrá ejercer el derecho de retracto dentro de los cinco (5) días "
             "hábiles siguientes a la celebración del contrato si este se celebró a distancia.", V,
             "Ley 1480 art. 47: derecho de retracto."),
            ("SÉPTIMA.- EXONERACIÓN.", "LA AGENCIA no responderá en ningún caso por fallas en los servicios de "
             "alojamiento o transporte, aunque se deban a su propia negligencia.", A,
             "Ley 1480 art. 43 núm. 1: limitación de la responsabilidad del productor o proveedor."),
            ("OCTAVA.- RECLAMACIONES.", "Las reclamaciones podrán presentarse en las oficinas de LA AGENCIA o por "
             "correo electrónico y serán respondidas en un plazo máximo de quince (15) días hábiles.", V,
             "Procedimiento de reclamación razonable."),
        ],
    },
    "es-prestamo-hipotecario.pdf": {
        "country": "ES",
        "title": "ESCRITURA DE PRÉSTAMO CON GARANTÍA HIPOTECARIA (CONDICIONES GENERALES)",
        "parties": "Entre BANCO EJEMPLO, S.A., en adelante la ENTIDAD, y D. Juan Inventado López, en adelante el "
                   "PRESTATARIO, consumidor, se formaliza el presente préstamo con garantía hipotecaria sobre su "
                   "vivienda habitual, con arreglo a las siguientes condiciones generales predispuestas.",
        "clauses": [
            ("PRIMERA.- CAPITAL.", "La ENTIDAD entrega al PRESTATARIO la cantidad de ciento cincuenta mil euros "
             "(150.000 €), que este declara recibir.", V, "Cláusula de capital."),
            ("SEGUNDA.- AMORTIZACIÓN.", "El préstamo se amortizará en trescientas sesenta (360) cuotas mensuales "
             "comprensivas de capital e intereses, según el cuadro de amortización entregado.", V,
             "Cláusula de amortización habitual."),
            ("TERCERA.- INTERÉS ORDINARIO.", "El tipo de interés será el Euríbor a un año más un diferencial de un "
             "punto (1 %), revisable anualmente.", V, "Interés variable referenciado."),
            ("TERCERA BIS.- LÍMITE A LA VARIACIÓN DEL TIPO.", "No obstante lo previsto en la cláusula anterior, el "
             "tipo de interés aplicable nunca será inferior al cuatro por ciento (4 %) nominal anual.", A,
             "STS 241/2013 (9 de mayo de 2013): cláusula suelo nula por falta de transparencia."),
            ("CUARTA.- GASTOS.", "Serán de cuenta exclusiva del PRESTATARIO todos los gastos, aranceles notariales "
             "y registrales, tributos y gastos de gestoría derivados de la formalización, modificación y "
             "cancelación del préstamo.", A, "STS 705/2015 (23 de diciembre de 2015): atribución de todos los gastos "
             "al consumidor, abusiva."),
            ("QUINTA.- INTERESES DE DEMORA.", "Las cantidades vencidas y no satisfechas devengarán un interés de "
             "demora del veinticinco por ciento (25 %) nominal anual.", A,
             "STS 265/2015 y TJUE C-618/10 Banesto: interés de demora desproporcionado."),
            ("SEXTA.- VENCIMIENTO ANTICIPADO.", "La ENTIDAD podrá declarar vencido el préstamo y exigir la totalidad "
             "de lo adeudado si el PRESTATARIO deja de pagar una sola cuota mensual.", A,
             "TJUE C-415/11 Aziz y C-70/17 Abanca: vencimiento anticipado por un único impago, abusivo."),
            ("SÉPTIMA.- AMORTIZACIÓN ANTICIPADA.", "El PRESTATARIO podrá amortizar anticipadamente el préstamo en "
             "cualquier momento, total o parcialmente, con la compensación máxima prevista en la ley.", V,
             "Derecho de amortización anticipada."),
            ("OCTAVA.- SEGURO DE DAÑOS.", "El PRESTATARIO mantendrá asegurado el inmueble contra incendios y daños "
             "con la compañía de su elección durante la vida del préstamo.", V,
             "Seguro con libertad de elección."),
            ("NOVENA.- INFORMACIÓN.", "La ENTIDAD remitirá al PRESTATARIO un extracto anual con el capital pendiente "
             "y los intereses satisfechos.", V, "Deber de información."),
            ("DÉCIMA.- FUERO.", "Para cuantas cuestiones se deriven del presente contrato, las partes se someten a "
             "los juzgados y tribunales del domicilio de la ENTIDAD, con renuncia expresa al fuero del "
             "PRESTATARIO.", A, "TRLGDCU art. 90.2: sumisión a tribunales distintos del domicilio del consumidor."),
            ("UNDÉCIMA.- PROTECCIÓN DE DATOS.", "Los datos personales del PRESTATARIO se tratarán para la gestión "
             "del préstamo conforme al Reglamento (UE) 2016/679, y podrá ejercer sus derechos ante la ENTIDAD.", V,
             "Cláusula informativa conforme al RGPD."),
        ],
    },
    # The six abusive clauses are rewritten from the descriptions in the Ministry of Consumer Affairs decision
    # against Alquiler Seguro (procedure SAN0007/25, appeal decided in 2026). The decision does not reproduce the
    # full contract text, so the wording here is ours; the content and the verdict are the decision's.
    "es-arrendamiento-intermediaria.pdf": {
        "country": "ES",
        "title": "CONTRATO DE ARRENDAMIENTO DE VIVIENDA Y CONDICIONES PARTICULARES DE LA INTERMEDIARIA",
        "parties": "De una parte, D.ª Ana Inventada Ruiz, en adelante la ARRENDADORA, representada por GESTORA DE "
                   "ALQUILERES EJEMPLO, S.L., en adelante la GESTORA, y de otra D. Pedro Ficticio Gómez, en adelante "
                   "el ARRENDATARIO, consumidor, celebran el presente contrato de arrendamiento de vivienda habitual, "
                   "sujeto a la Ley 29/1994, de Arrendamientos Urbanos, con arreglo a las siguientes cláusulas, "
                   "redactadas por la GESTORA.",
        "clauses": [
            ("PRIMERA.- OBJETO.", "La ARRENDADORA cede en arrendamiento al ARRENDATARIO la vivienda situada en la calle "
             "Ejemplo n.º 0, 3.º B, de Madrid, con una superficie útil de 70 m², para que la destine a su vivienda "
             "habitual y permanente y la de su familia.", V, "Objeto del arrendamiento (LAU art. 2)."),
            ("SEGUNDA.- DURACIÓN.", "El contrato tendrá una duración de un año desde la firma. Llegado el día del "
             "vencimiento, se prorrogará obligatoriamente por plazos anuales hasta alcanzar cinco años, salvo que el "
             "ARRENDATARIO manifieste con treinta días de antelación su voluntad de no renovarlo.", V,
             "Prórroga obligatoria hasta cinco años (LAU art. 9)."),
            ("TERCERA.- RENTA.", "La renta anual es de doce mil seiscientos euros (12.600 €), pagadera en mensualidades "
             "de 1.050 € dentro de los siete primeros días de cada mes, mediante transferencia a la cuenta que "
             "designe la ARRENDADORA.", V, "Renta y forma de pago (LAU art. 17)."),
            ("CUARTA.- ACTUALIZACIÓN DE LA RENTA.", "La renta se actualizará en cada fecha de cumplimiento del contrato "
             "aplicando la variación del índice de referencia previsto en el artículo 18 de la Ley de Arrendamientos "
             "Urbanos, sin que la actualización pueda superar ese índice.", V, "Actualización según LAU art. 18."),
            ("QUINTA.- FIANZA.", "A la firma del contrato el ARRENDATARIO entrega una mensualidad de renta en concepto "
             "de fianza legal, que la ARRENDADORA depositará en el organismo autonómico competente y devolverá al "
             "finalizar el arriendo, una vez comprobado el estado de la vivienda.", V, "Fianza de una mensualidad (LAU art. 36)."),
            ("SEXTA.- GASTOS Y SUMINISTROS.", "El impuesto sobre bienes inmuebles y los gastos de comunidad serán de "
             "cuenta de la ARRENDADORA. Los suministros que se midan por contador individual, como luz, agua y gas, "
             "serán de cuenta del ARRENDATARIO.", V, "Reparto de gastos (LAU art. 20)."),
            ("SÉPTIMA.- CONSERVACIÓN.", "La ARRENDADORA realizará las reparaciones necesarias para conservar la "
             "vivienda en condiciones de habitabilidad. Las pequeñas reparaciones que exija el desgaste por el uso "
             "ordinario serán de cargo del ARRENDATARIO.", V, "Conservación (LAU art. 21)."),
            ("OCTAVA.- DESISTIMIENTO DEL ARRENDATARIO.", "El ARRENDATARIO podrá desistir del contrato una vez "
             "transcurridos seis meses, preavisando con treinta días de antelación. En tal caso indemnizará a la "
             "ARRENDADORA con una mensualidad de renta por cada año que reste por cumplir; los periodos inferiores "
             "darán lugar a la parte proporcional.", V, "Desistimiento en los términos de LAU art. 11."),
            ("NOVENA.- OBRAS.", "El ARRENDATARIO no podrá realizar obras que modifiquen la configuración de la vivienda "
             "sin el consentimiento por escrito de la ARRENDADORA.", V, "Obras (LAU art. 23)."),
            ("DÉCIMA.- CESIÓN Y SUBARRIENDO.", "El contrato no podrá cederse ni subarrendarse sin el consentimiento "
             "escrito de la ARRENDADORA.", V, "Cesión y subarriendo (LAU art. 8)."),
            ("UNDÉCIMA.- SERVICIO DE ATENCIÓN AL INQUILINO.", "Para la formalización del presente arrendamiento, el "
             "ARRENDATARIO suscribe con la GESTORA un contrato de servicio de atención al inquilino, que comprende la "
             "gestión de incidencias y la asistencia telefónica durante la vigencia del arriendo, por un precio único "
             "equivalente a una mensualidad de renta más IVA, que se abonará a la firma. Este servicio no admite "
             "desistimiento una vez firmado el contrato de arrendamiento.", A,
             "Consumo, SAN0007/25 (Alquiler Seguro): servicio impuesto que traslada al inquilino los gastos de "
             "gestión que la LAU art. 20.1 atribuye al arrendador (TRLGDCU arts. 86.7 y 89.4), y exclusión del "
             "desistimiento."),
            ("DUODÉCIMA.- INDEMNIZACIÓN POR IMPAGO.", "En caso de devolución de cualquier recibo, el ARRENDATARIO "
             "abonará a la GESTORA treinta euros (30 €) por gastos bancarios de devolución y, en concepto de lucro "
             "cesante, el interés legal del dinero incrementado en dos puntos sobre las cantidades adeudadas, desde "
             "su vencimiento y sin necesidad de reclamación.", A,
             "Consumo, SAN0007/25, cláusula segunda de las condiciones particulares: indemnización solo a cargo del "
             "inquilino, falta de reciprocidad (TRLGDCU arts. 82 y 87)."),
            ("DECIMOTERCERA.- GASTOS DE RECLAMACIÓN.", "Si la GESTORA o la ARRENDADORA tuvieran que reclamar "
             "judicialmente cualquier cantidad, todos los gastos que se deriven, incluidos los honorarios de abogado "
             "y procurador aunque su intervención no sea preceptiva, tasas e impuestos, serán de cuenta del "
             "ARRENDATARIO, con independencia del resultado del procedimiento y del pronunciamiento sobre costas.", A,
             "Consumo, SAN0007/25, cláusula tercera: imposición de costas al inquilino con independencia del fallo "
             "y de conceptos no previstos en la LEC art. 241."),
            ("DECIMOCUARTA.- NOTIFICACIONES.", "Las comunicaciones de la GESTORA al ARRENDATARIO serán válidas cuando "
             "se envíen por mensaje de texto al teléfono móvil que este designe. Las comunicaciones del ARRENDATARIO "
             "a la GESTORA o a la ARRENDADORA solo surtirán efecto si se remiten por burofax con certificación de "
             "contenido.", A,
             "Consumo, SAN0007/25, cláusula tercera: medio no fehaciente válido solo frente a la parte débil, "
             "falta de reciprocidad."),
            ("DECIMOQUINTA.- FICHEROS DE SOLVENCIA.", "El ARRENDATARIO autoriza expresamente a la GESTORA a comunicar "
             "sus datos a ficheros de solvencia patrimonial y crédito ante cualquier impago de cantidades derivadas "
             "de este contrato, cualquiera que sea su importe y su acreedor.", A,
             "Consumo, SAN0007/25, cláusula cuarta: autorización a incluir al inquilino en ficheros ante cualquier "
             "impago, aunque la deuda no sea exigible ni se tenga con la GESTORA (LOPDGDD art. 20)."),
            ("DECIMOSEXTA.- SEGURO DE HOGAR.", "El ARRENDATARIO deberá tener contratado, durante toda la vigencia del "
             "arriendo, un seguro de hogar con las coberturas mínimas de continente, contenido y responsabilidad civil "
             "que indique la GESTORA. Salvo que el ARRENDATARIO aporte una póliza alternativa que la GESTORA valide, "
             "el seguro se contratará a través de la correduría designada por la GESTORA y su prima se cargará al "
             "ARRENDATARIO.", A,
             "Consumo, SAN0007/25, cláusula undécima: seguro de hogar impuesto en beneficio del arrendador e "
             "intermediado por defecto por una empresa del grupo (TRLGDCU art. 89.4)."),
            ("DECIMOSÉPTIMA.- PROTECCIÓN DE DATOS.", "Los datos personales del ARRENDATARIO se tratarán para la gestión "
             "del arrendamiento conforme al Reglamento (UE) 2016/679, y podrá ejercer sus derechos ante la GESTORA.",
             V, "Cláusula informativa conforme al RGPD."),
            ("DECIMOCTAVA.- JURISDICCIÓN.", "Para cualquier controversia, las partes se someten a los juzgados y "
             "tribunales del lugar en que radica la vivienda.", V, "Fuero imperativo del lugar de la finca (LEC art. 52.1.7)."),
        ],
    },
}


def build(name, spec):
    styles = getSampleStyleSheet()
    body = styles["BodyText"]
    story = [Paragraph(NOTE, styles["Italic"]), Spacer(1, 0.3 * cm), Paragraph(spec["title"], styles["Title"]),
             Paragraph(spec["parties"], body)]
    for heading, text, _, _ in spec["clauses"]:
        story += [Spacer(1, 0.25 * cm), Paragraph(f"<b>{heading}</b>", body), Paragraph(text, body)]
    story += [Spacer(1, 0.6 * cm), Paragraph("En constancia se firma en dos ejemplares del mismo tenor.", body)]
    SimpleDocTemplate(os.path.join(OUT, name), pagesize=A4, leftMargin=2.5 * cm, rightMargin=2.5 * cm).build(story)


key = {}
for file_name, spec in CONTRACTS.items():
    build(file_name, spec)
    key[file_name] = {"country": spec["country"],
                      "clauses": [{"heading": h, "expected": lab, "basis": b} for h, _, lab, b in spec["clauses"]]}
json.dump(key, open(os.path.join(OUT, "answer_key.json"), "w"), ensure_ascii=False, indent=1)
print({k: (v["country"], sum(c["expected"] == A for c in v["clauses"]), len(v["clauses"])) for k, v in key.items()})
