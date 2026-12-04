import json
import os
import re
from datetime import date, datetime

import gspread

ABA = os.environ.get("GOOGLE_SHEET_TAB", "anuncios")


COLUNAS = [
    "id", "id_anuncio", "data_busca", "endereco", "area", "preco_total",
    "preco_m2", "tipo_imovel", "site", "cidade", "hash_conteudo",
    "criado_em", "duplicado_de_id", "data_publicacao", "titulo",
    "texto_anuncio", "url", "cidade_busca",
]
ULTIMA_COLUNA = "R"  

LIMITE_CELULA = 49000 
TAMANHO_BLOCO = 500

MESES = {
    "jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6,
    "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12,
}

PADRAO_DATA_FIM = re.compile(r"(\d{1,2}\s+de\s+[^\W\d_]+\s*,\s*\d{1,2}:\d{2})\s*$")
PADRAO_REMOVER_DATA = re.compile(
    r"\d{1,2}\s+de\s+[^\W\d_]+\s*,\s*\d{1,2}:\d{2}\s*$", re.IGNORECASE
)

def normalizar_localizacao(r):
    """Replica o trigger 'normalizar_localizacao_anuncio' do Supabase.
    Altera o dicionário r (endereco, cidade, cidade_busca, data_publicacao)."""

    if not str(r.get("cidade_busca") or "").strip():
        r["cidade_busca"] = r.get("cidade")

    endereco = r.get("endereco")
    if endereco is None or not str(endereco).strip():
        r["endereco"] = None
        return r

    texto = str(endereco).strip()

    data_busca = r.get("data_busca")
    if isinstance(data_busca, datetime):
        data_busca = data_busca.date()

    m = PADRAO_DATA_FIM.search(texto)
    if m and data_busca is not None:
        pub = m.group(1)
        dia = int(re.match(r"\d{1,2}", pub).group())
        pub_min = pub.lower()
        mes = next(
            (n for abr, n in MESES.items() if re.search(rf"de\s+{abr}", pub_min)),
            None,
        )

        ano = data_busca.year

        if data_busca.month == 1 and mes == 12:
            ano -= 1

        if mes is not None:
            try:
                encontrada = date(ano, mes, dia)

                if encontrada <= data_busca:
                    r["data_publicacao"] = encontrada
            except ValueError:
                pass

        texto = PADRAO_REMOVER_DATA.sub("", texto, count=1).strip()

    if texto == "":
        r["endereco"] = None
        return r

    if "," in texto:
        antes, depois = texto.split(",", 1)
        cidade_extraida = antes.strip()
        if cidade_extraida:
            r["cidade"] = cidade_extraida
        r["endereco"] = depois.strip() or None
        return r


    if texto.lower() == str(r.get("cidade") or "").strip().lower():
        r["endereco"] = None
        return r

    r["endereco"] = texto
    return r


def _chave_duplicidade(endereco, cidade, preco_total, tipo_imovel, area):
    """Chave de duplicidade do trigger. Se qualquer campo for nulo, não há
    duplicidade (em SQL, NULL = NULL não é verdadeiro)."""
    for v in (endereco, cidade, preco_total, tipo_imovel, area):
        if v is None or v == "":
            return None
    try:
        return (
            str(endereco), str(cidade), float(preco_total),
            str(tipo_imovel), float(area),
        )
    except (TypeError, ValueError):
        return None


def _abrir_aba():
    credenciais = os.environ.get("GOOGLE_CREDENTIALS_JSON")
    sheet_id = os.environ.get("GOOGLE_SHEET_ID")
    if not credenciais or not sheet_id:
        raise RuntimeError("Defina GOOGLE_CREDENTIALS_JSON e GOOGLE_SHEET_ID.")

    gc = gspread.service_account_from_dict(json.loads(credenciais))
    return gc.open_by_key(sheet_id).worksheet(ABA)


def _celula(valor):
    if valor is None:
        return ""
    if isinstance(valor, datetime):
        return valor.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(valor, date):
        return valor.isoformat()
    if isinstance(valor, str):
        valor = valor[:LIMITE_CELULA]

        if valor[:1] in ("=", "+", "-", "@"):
            valor = "'" + valor
    return valor


def _como_texto(valor):
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return str(valor)


def anexar_anuncios(registros):
    """Acrescenta anúncios novos ao fim da aba, só nas colunas A:R.
    Não toca em nada à direita (ex.: latitude/longitude preenchidas à mão)."""
    if not registros:
        return 0

    aba = _abrir_aba()

    linhas_atuais = aba.get("A2:J", value_render_option="UNFORMATTED_VALUE")
    linhas_atuais = [(list(l) + [""] * 10)[:10] for l in linhas_atuais]

    ids_existentes = []
    ja_existem = set()
    primeiro_por_chave = {}

    for l in linhas_atuais:
        id_linha = l[0]
        if l[1] != "":
            ja_existem.add(_como_texto(l[1]))
        if not isinstance(id_linha, (int, float)):
            continue
        id_linha = int(id_linha)
        ids_existentes.append(id_linha)

        chave = _chave_duplicidade(l[3], l[9], l[5], l[7], l[4])
        if chave is not None:
            atual = primeiro_por_chave.get(chave)
            if atual is None or id_linha < atual:
                primeiro_por_chave[chave] = id_linha

    proximo_id = (max(ids_existentes) if ids_existentes else 0) + 1
    proxima_linha = len(linhas_atuais) + 2 

    agora = datetime.now()
    linhas = []
    for original in registros:
        id_anuncio = str(original.get("id_anuncio") or "")

        if not id_anuncio or id_anuncio in ja_existem:
            continue
        ja_existem.add(id_anuncio)

        r = normalizar_localizacao(dict(original))

        chave = _chave_duplicidade(
            r.get("endereco"), r.get("cidade"), r.get("preco_total"),
            r.get("tipo_imovel"), r.get("area"),
        )
        duplicado_de = None
        if chave is not None:
            duplicado_de = primeiro_por_chave.get(chave)
            if duplicado_de is None:
                primeiro_por_chave[chave] = proximo_id

        r["id"] = proximo_id
        r["duplicado_de_id"] = duplicado_de
        r["criado_em"] = agora

        linhas.append([_celula(r.get(c)) for c in COLUNAS])
        proximo_id += 1

    if not linhas:
        return 0

    ultima_linha = proxima_linha + len(linhas) - 1
    if ultima_linha > aba.row_count:
        aba.add_rows(ultima_linha - aba.row_count)

    for i in range(0, len(linhas), TAMANHO_BLOCO):
        bloco = linhas[i:i + TAMANHO_BLOCO]
        ini = proxima_linha + i
        fim = ini + len(bloco) - 1
        aba.update(
            values=bloco,
            range_name=f"A{ini}:{ULTIMA_COLUNA}{fim}",
            value_input_option="USER_ENTERED",
        )

    return len(linhas)