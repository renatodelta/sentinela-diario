#!/usr/bin/env python3
"""Gera e publica automaticamente um artigo inedito no Blog Sentinela Diario.

Usa a API do Google Gemini para gerar o conteudo (entre 700 e 900 palavras) e
a imagem de capa (1280x720), salva o HTML no padrao editorial do blog, atualiza
blog/index.html, sitemap.xml e data/blog_topics_history.json.
"""

from __future__ import annotations

import base64
import html
import io
import json
import os
import re
import sys
import textwrap
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = Path(__file__).resolve().parent.parent
BLOG_DIR = ROOT_DIR / "blog"
BLOG_IMG_DIR = BLOG_DIR / "img"
BLOG_INDEX_PATH = BLOG_DIR / "index.html"
SITEMAP_PATH = ROOT_DIR / "sitemap.xml"
HISTORY_PATH = ROOT_DIR / "data" / "blog_topics_history.json"

BASE_URL = "https://sentineladiario.com"
BRT = timezone(timedelta(hours=-3))

MIN_WORDS = 700
MAX_WORDS = 900
TARGET_MIN_WORDS = 740
TARGET_MAX_WORDS = 860

MESES_PT = [
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
]

RECURRING_TOPICS = [
    "Impugnação de edital e pedido de esclarecimento na Lei 14.133/2021: prazos e impacto no Diário Oficial",
    "Inexequibilidade de proposta em pregão eletrônico: como responder diligências sem ser desclassificado",
    "Intenção de recurso e contrarrazões após a habilitação no pregão: prazos e erros comuns",
    "Reequilíbrio econômico-financeiro vs. repactuação vs. reajuste em contratos públicos",
    "Cadastro de Reserva e convocação de licitante remanescente: como não perder a chamada no Diário Oficial",
    "Emissão de Nota de Empenho e Ordem de Fornecimento: quando começa a contar o prazo de entrega",
    "Habilitação jurídica e regularidade fiscal no SICAF: certidões vencidas durante a execução do contrato",
    "Garantia contratual na Lei 14.133/2021 (caução, seguro-garantia e fiança bancária): prazos de apresentação",
    "Dispensa eletrônica de licitação: regras, limites de valor e cuidados na publicação do extrato",
    "Impedimento de licitar e declaração de inidoneidade (CEIS/CNEP): reflexos do Diário Oficial na empresa",
    "Subcontratação em contratos administrativos: o que a lei permite e o que precisa sair publicado",
    "Recebimento provisório e definitivo de bens e serviços: como evitar atrasos no atesto e no pagamento",
    "Alteração de razão social, quadro societário ou CNPJ filial durante contrato público vigente",
    "Desistência de proposta após a fase de lances: quando gera multa e penalidade no Diário Oficial",
    "Acréscimos e supressões de até 25% (ou 50% em reforma): limites legais e formalização por aditivo",
    "Vício ou defeito na entrega ao órgão público: como funciona a notificação de substituição e prazo de defesa",
    "Pregão por maior desconto vs. menor preço por lote: riscos de jogo de planilha e glosas",
    "Atestado de capacidade técnica: como comprovar exigências do edital sem cair em inabilitação",
    "Inexecução parcial ou atraso injustificado na entrega: dosimetria das sanções na Lei 14.133/2021",
    "Vigência de contrato de fornecimento contínuo: renovação por até 10 anos e publicação do termo aditivo",
    "Pagamento fora de prazo pela Administração Pública: atualização monetária e ordem cronológica",
    "Credenciamento e pré-qualificação na Lei 14.133/2021: como acompanhar chamadas públicas e resultados",
    "Substituição de marca ou produto contratado durante a execução: pedido formal e publicação oficial",
    "Fiscalização de contratos públicos: o papel do fiscal técnico e administrativo e os registros formais",
]


def slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    norm = re.sub(r"[^a-zA-Z0-9]+", "-", norm.lower()).strip("-")
    norm = re.sub(r"-{2,}", "-", norm)
    return norm[:68].rstrip("-")


def strip_html(raw: str) -> str:
    return re.sub(r"<[^>]+>", " ", raw or "")


def count_words(text: str) -> int:
    return len(re.findall(r"\b[\wÀ-ÖØ-öø-ÿ-]+\b", strip_html(text)))


def load_existing_posts() -> list[dict[str, str]]:
    posts: list[dict[str, str]] = []
    for path in sorted(BLOG_DIR.glob("*.html")):
        if path.name == "index.html":
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        h1_match = re.search(r"<h1>(.*?)</h1>", content, re.DOTALL | re.IGNORECASE)
        title = html.unescape(strip_html(h1_match.group(1))).strip() if h1_match else path.stem
        posts.append({"slug": path.stem, "filename": path.name, "title": title})
    return posts


def load_history(existing_posts: list[dict[str, str]]) -> list[dict[str, Any]]:
    if HISTORY_PATH.exists():
        try:
            data = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                known_slugs = {item.get("slug") for item in data}
                for post in existing_posts:
                    if post["slug"] not in known_slugs:
                        data.append({
                            "slug": post["slug"],
                            "title": post["title"],
                            "topic": post["title"],
                            "published_at": "2026-11-23",
                        })
                return data
        except Exception:
            pass

    return [
        {
            "slug": post["slug"],
            "title": post["title"],
            "topic": post["title"],
            "published_at": "2026-11-23",
        }
        for post in existing_posts
    ]


def save_history(history: list[dict[str, Any]]) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_PATH.write_text(
        json.dumps(history, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def list_available_gemini_models(api_key: str) -> list[str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    models = []
    for item in resp.json().get("models", []):
        methods = item.get("supportedGenerationMethods") or []
        if "generateContent" in methods:
            name = (item.get("name") or "").replace("models/", "")
            if name and "embedding" not in name and "aqa" not in name:
                models.append(name)
    return models


def pick_text_models(api_key: str) -> list[str]:
    preferred = [
        os.getenv("GEMINI_TEXT_MODEL", "").strip(),
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-3-flash-preview",
        "gemini-2.0-flash",
        "gemini-flash-latest",
    ]
    ordered: list[str] = [m for m in preferred if m]
    try:
        available = list_available_gemini_models(api_key)
        flash_models = [m for m in available if "flash" in m and "image" not in m and "tts" not in m and "audio" not in m]
        other_models = [m for m in available if "pro" in m and "image" not in m]
        for m in flash_models + other_models + available:
            if m not in ordered and "image" not in m and "tts" not in m:
                ordered.append(m)
    except Exception as exc:
        print(f"[warn] Não foi possível listar modelos Gemini: {exc}")
    return ordered


def call_gemini_json(api_key: str, prompt: str, models_to_try: list[str]) -> dict[str, Any]:
    last_err: Exception | None = None
    for model in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.7,
                "responseMimeType": "application/json",
            },
        }
        resp = requests.post(url, json=payload, timeout=90)
        if resp.status_code == 404:
            print(f"[warn] Modelo {model} retornou 404, tentando próximo...")
            continue
        if not resp.ok:
            print(f"[warn] Erro HTTP {resp.status_code} no modelo {model}: {resp.text[:400]}")
            last_err = requests.HTTPError(f"{resp.status_code} for {model}", response=resp)
            continue
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"Resposta vazia do Gemini ({model}): {data}")
        parts = candidates[0].get("content", {}).get("parts", [])
        raw_text = "".join(p.get("text", "") for p in parts).strip()
        raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE).strip()
        return json.loads(raw_text)
    raise RuntimeError(f"Nenhum modelo Gemini funcionou. Último erro: {last_err}")


def article_word_count(article: dict[str, Any]) -> int:
    chunks: list[str] = [
        article.get("h1", ""),
        *article.get("intro_paragraphs", []),
    ]
    for sec in article.get("sections_before_cta", []) + article.get("sections_after_cta", []):
        chunks.append(sec.get("h2", ""))
        chunks.extend(sec.get("paragraphs", []))
        chunks.extend(sec.get("bullets", []))
        chunks.extend(sec.get("numbered", []))
        for sub in sec.get("subsections", []):
            chunks.append(sub.get("h3", ""))
            chunks.extend(sub.get("paragraphs", []))

    table = article.get("comparison_table") or {}
    chunks.extend(table.get("headers", []))
    for row in table.get("rows", []):
        chunks.extend(row)

    for faq in article.get("faqs", []):
        chunks.append(faq.get("question", ""))
        chunks.append(faq.get("answer", ""))

    chunks.extend(article.get("conclusion", []))
    # Inclui tambem os textos fixos dos 2 blocos de CTA obrigatorios
    chunks.append(
        "Quer receber no WhatsApp sempre que o seu CNPJ aparecer no Diário Oficial? "
        "O Sentinela Diário lê os Diários Oficiais todos os dias e envia o resumo com página, "
        "contrato e valor direto no seu WhatsApp e e-mail. Teste grátis aqui "
        "Quer receber no WhatsApp sempre que o seu CNPJ aparecer no Diário Oficial? "
        "Cadastre seu CNPJ em menos de 1 minuto e receba os próximos alertas de publicação "
        "gratuitamente por 15 dias. Teste grátis aqui"
    )
    return count_words(" ".join(chunks))


def build_generation_prompt(existing_titles: list[str], candidate_topics: list[str]) -> str:
    titles_str = "\n".join(f"- {t}" for t in existing_titles)
    topics_str = "\n".join(f"- {t}" for t in candidate_topics[:12])
    return f"""Você é o editor-chefe do Blog Sentinela Diário (https://sentineladiario.com/blog/), um portal brasileiro voltado para empresas que participam de licitações públicas, fornecem para prefeituras, estados e União, e precisam acompanhar contratos, prazos, aditivos, sanções e publicações no Diário Oficial (DOU, DOE, DOM e PNCP).

TAREFA:
Escreva um artigo **100% INÉDITO** seguindo exatamente a linha editorial, o tom prático/jurídico-empresarial e a estrutura dos artigos do Sentinela Diário.

ARTIGOS JÁ PUBLICADOS (PROIBIDO repetir tema, título ou ângulo):
{titles_str}

SUGESTÕES DE TEMAS RECORRENTES AINDA NÃO PUBLICADOS (escolha um deles, ou crie outro tema inédito igualmente recorrente para licitantes caso todos pareçam próximos dos publicados):
{topics_str}

REGRAS OBRIGATÓRIAS DE TAMANHO E ESTRUTURA:
1. O corpo total do artigo (soma de título H1, introdução, seções, tabela, FAQ, conclusão e os 2 blocos de CTA de ~65 palavras) deve ter **ESTRITAMENTE entre {TARGET_MIN_WORDS} e {TARGET_MAX_WORDS} palavras** (limite absoluto: entre {MIN_WORDS} e {MAX_WORDS} palavras).
2. Linguagem: Português do Brasil, claro, objetivo, técnico na medida certa (citando a Lei nº 14.133/2021 quando pertinente), focado em evitar perda de prazos, multas ou prejuízos financeiros.
3. NÃO inclua os blocos de CTA no JSON — eles serão inseridos automaticamente pelo sistema no meio e no final do artigo.
4. Gere um JSON válido exatamente com esta estrutura (sem markdown em volta):
{{
  "topic_summary": "Resumo curto do tema escolhido",
  "slug": "slug-seo-em-minusculas-sem-acentos",
  "meta_title": "Título SEO curto (50-65 chars) | Sentinela Diário",
  "meta_description": "Meta description persuasiva entre 135 e 160 caracteres.",
  "category": "Ex: Licitações e Editais",
  "breadcrumb_label": "Rótulo curto de 3 a 5 palavras",
  "h1": "Título principal do artigo (H1)",
  "excerpt": "Resumo de 1 a 2 frases para o card da página inicial do blog.",
  "reading_time_min": 5,
  "image_prompt": "Detailed editorial photography prompt in English for a 16:9 realistic business/legal office scene representing this topic, clean modern lighting, no text, no watermarks, no letters.",
  "image_search_queries": ["2-3 word English photo search query specific to this article", "alternative 2-3 word business/legal photo query", "third 2-3 word office/document photo query"],
  "image_alt": "Descrição da imagem em português para atributo alt",
  "image_caption": "Legenda curta da imagem ligada ao benefício prático do artigo.",
  "intro_paragraphs": [
    "Parágrafo 1 direto respondendo à dor principal do licitante.",
    "Parágrafo 2 conectando com a prática no Diário Oficial e impacto no negócio."
  ],
  "sections_before_cta": [
    {{
      "h2": "Primeiro subtítulo H2",
      "paragraphs": ["Parágrafo explicativo."],
      "bullets": ["<strong>Ponto 1:</strong> explicação objetiva.", "<strong>Ponto 2:</strong> explicação objetiva.", "<strong>Ponto 3:</strong> explicação objetiva."],
      "numbered": []
    }},
    {{
      "h2": "Segundo subtítulo H2",
      "paragraphs": ["Parágrafo explicativo."],
      "bullets": [],
      "numbered": ["<strong>Passo 1:</strong> detalhe.", "<strong>Passo 2:</strong> detalhe.", "<strong>Passo 3:</strong> detalhe."]
    }}
  ],
  "comparison_table": {{
    "headers": ["Critério", "Cenário Manual / Reativo", "Gestão Preventiva / Automatizada"],
    "rows": [
      ["...", "...", "..."],
      ["...", "...", "..."],
      ["...", "...", "..."]
    ]
  }},
  "sections_after_cta": [
    {{
      "h2": "Terceiro subtítulo H2 (como agir na prática ou evitar erros)",
      "paragraphs": ["Parágrafo prático."],
      "bullets": ["<strong>Ação 1:</strong> explicação.", "<strong>Ação 2:</strong> explicação.", "<strong>Ação 3:</strong> explicação."],
      "numbered": []
    }}
  ],
  "faqs": [
    {{"question": "Pergunta frequente 1?", "answer": "Resposta objetiva em 2-3 frases."}},
    {{"question": "Pergunta frequente 2?", "answer": "Resposta objetiva em 2-3 frases."}},
    {{"question": "Pergunta frequente 3?", "answer": "Resposta objetiva em 2-3 frases."}}
  ],
  "conclusion": [
    "Parágrafo final de conclusão reforçando controle de prazos e segurança jurídica."
  ]
}}"""


def build_length_adjustment_prompt(article: dict[str, Any], current_words: int) -> str:
    direction = "CURTO" if current_words < MIN_WORDS else "LONGO"
    action = (
        f"EXPANDA o conteúdo adicionando detalhes práticos, exemplos e explicações úteis para chegar entre {TARGET_MIN_WORDS} e {TARGET_MAX_WORDS} palavras"
        if current_words < MIN_WORDS
        else f"ENXUGUE o conteúdo removendo redundâncias e encurtando parágrafos para chegar entre {TARGET_MIN_WORDS} e {TARGET_MAX_WORDS} palavras"
    )
    return f"""O artigo JSON abaixo ficou muito {direction}: ele tem {current_words} palavras no total (contando os ~65 palavras dos blocos fixos de CTA), mas precisa ficar ESTRITAMENTE entre {MIN_WORDS} e {MAX_WORDS} palavras (ideal: {TARGET_MIN_WORDS}-{TARGET_MAX_WORDS}).

{action}, mantendo EXATAMENTE a mesma estrutura JSON, o mesmo tema, o mesmo slug e a mesma qualidade técnica. Retorne apenas o JSON atualizado:

{json.dumps(article, ensure_ascii=False)}"""


def discover_image_models(api_key: str) -> tuple[list[str], list[str]]:
    imagen_models: list[str] = []
    gemini_img_models: list[str] = []
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
        resp = requests.get(url, timeout=30)
        if resp.ok:
            for item in resp.json().get("models", []):
                name = (item.get("name") or "").replace("models/", "")
                methods = item.get("supportedGenerationMethods") or []
                if "imagen" in name and "predict" in methods:
                    imagen_models.append(name)
                elif "image" in name and "generateContent" in methods:
                    gemini_img_models.append(name)
    except Exception as exc:
        print(f"[warn] Erro ao listar modelos de imagem Gemini: {exc}")

    for default_im in ("imagen-4.0-generate-001", "imagen-3.0-generate-002"):
        if default_im not in imagen_models:
            imagen_models.append(default_im)
    for default_gm in ("gemini-2.5-flash-image", "gemini-3-pro-image-preview", "gemini-2.0-flash-exp-image-generation"):
        if default_gm not in gemini_img_models:
            gemini_img_models.append(default_gm)
    return imagen_models, gemini_img_models


def _build_photo_queries(slug: str, search_queries: list[str] | None) -> list[str]:
    defaults = [
        "business office laptop",
        "legal contract signing",
        "corporate meeting desk",
        "financial spreadsheet laptop",
        "lawyer office documents",
        "government building architecture",
    ]
    idx = sum(ord(c) for c in slug) % len(defaults)
    rotated_defaults = defaults[idx:] + defaults[:idx]
    cleaned = [q.strip() for q in (search_queries or []) if isinstance(q, str) and q.strip()]
    seen: set[str] = set()
    ordered: list[str] = []
    for q in cleaned + rotated_defaults:
        ql = q.lower()
        if ql not in seen:
            seen.add(ql)
            ordered.append(q)
    return ordered[:6]


def fetch_pexels_photo(out_path: Path, queries: list[str]) -> bool:
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not pexels_key:
        return False
    for q in queries[:3]:
        try:
            resp = requests.get(
                "https://api.pexels.com/v1/search",
                params={"query": q, "orientation": "landscape", "size": "large", "per_page": 5},
                headers={"Authorization": pexels_key},
                timeout=25,
            )
            if not resp.ok:
                print(f"[warn] Pexels HTTP {resp.status_code} para '{q}'")
                continue
            for photo in resp.json().get("photos") or []:
                img_url = (photo.get("src") or {}).get("large2x") or (photo.get("src") or {}).get("large")
                if not img_url:
                    continue
                img_resp = requests.get(img_url, timeout=25)
                if img_resp.ok and len(img_resp.content) > 15_000:
                    save_resized_jpg(img_resp.content, out_path)
                    print(f"[ok] Foto contextual obtida via Pexels (query='{q}').")
                    return True
        except Exception as exc:
            print(f"[warn] Pexels query '{q}' falhou: {exc}")
    return False


def fetch_openverse_photo(out_path: Path, slug: str, search_queries: list[str] | None = None) -> bool:
    queries = _build_photo_queries(slug, search_queries)
    for q in queries:
        try:
            resp = requests.get(
                "https://api.openverse.org/v1/images/",
                params={
                    "q": q,
                    "aspect_ratio": "wide",
                    "license_type": "commercial",
                    "page_size": 10,
                },
                headers={"User-Agent": "SentinelaDiarioBlogBot/1.0 (https://sentineladiario.com)"},
                timeout=25,
            )
            if not resp.ok:
                print(f"[warn] Openverse HTTP {resp.status_code} para '{q}'")
                continue
            results = resp.json().get("results") or []
            for item in results:
                img_url = item.get("url")
                if not img_url:
                    continue
                try:
                    img_resp = requests.get(img_url, headers={"User-Agent": "SentinelaDiarioBlogBot/1.0"}, timeout=25)
                    if img_resp.ok and len(img_resp.content) > 15_000:
                        save_resized_jpg(img_resp.content, out_path)
                        print(f"[ok] Foto contextual obtida via Openverse (query='{q}').")
                        return True
                except Exception:
                    continue
        except Exception as exc:
            print(f"[warn] Openverse query '{q}' falhou: {exc}")
    return False


def fetch_wikimedia_photo(out_path: Path, queries: list[str]) -> bool:
    blocked_terms = ("handcuff", "arrest", "mugshot", "efta", "diagram", "chart", "logo", "icon", "scan")
    headers = {"User-Agent": "SentinelaDiarioBlogBot/1.0 (https://sentineladiario.com)"}
    for q in queries:
        try:
            resp = requests.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrnamespace": 6,
                    "gsrsearch": q,
                    "gsrlimit": 12,
                    "prop": "imageinfo",
                    "iiprop": "url|size|mime",
                    "iiurlwidth": 1280,
                    "format": "json",
                },
                headers=headers,
                timeout=25,
            )
            if not resp.ok:
                print(f"[warn] Wikimedia HTTP {resp.status_code} para '{q}'")
                continue
            pages = list((resp.json().get("query") or {}).get("pages", {}).values())
            for page in pages:
                title_lower = (page.get("title") or "").lower()
                if any(bad in title_lower for bad in blocked_terms):
                    continue
                info = (page.get("imageinfo") or [{}])[0]
                mime = info.get("mime", "")
                w = info.get("width") or 0
                h = info.get("height") or 0
                if mime not in ("image/jpeg", "image/png") or w < 800 or h <= 0 or w <= h:
                    continue
                img_url = info.get("thumburl") or info.get("url")
                if not img_url:
                    continue
                try:
                    img_resp = requests.get(img_url, headers=headers, timeout=25)
                    if img_resp.ok and len(img_resp.content) > 15_000:
                        save_resized_jpg(img_resp.content, out_path)
                        print(f"[ok] Foto contextual obtida via Wikimedia Commons (query='{q}').")
                        return True
                except Exception:
                    continue
        except Exception as exc:
            print(f"[warn] Wikimedia query '{q}' falhou: {exc}")
    return False


def generate_cover_image(
    api_key: str,
    image_prompt: str,
    out_path: Path,
    title_fallback: str,
    category_fallback: str,
    search_queries: list[str] | None = None,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    imagen_models, gemini_img_models = discover_image_models(api_key)

    # 1) Tenta modelos Imagen via :predict
    for imagen_model in imagen_models:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{imagen_model}:predict?key={api_key}"
            payload = {
                "instances": [{"prompt": image_prompt}],
                "parameters": {"sampleCount": 1, "aspectRatio": "16:9"},
            }
            resp = requests.post(url, json=payload, timeout=90)
            if resp.ok:
                preds = resp.json().get("predictions") or []
                if preds and preds[0].get("bytesBase64Encoded"):
                    img_bytes = base64.b64decode(preds[0]["bytesBase64Encoded"])
                    save_resized_jpg(img_bytes, out_path)
                    print(f"[ok] Imagem gerada via {imagen_model}.")
                    return
            else:
                print(f"[warn] {imagen_model} HTTP {resp.status_code}: {resp.text[:200]}")
        except Exception as exc:
            print(f"[warn] {imagen_model} falhou: {exc}")

    # 2) Tenta modelos Gemini Image via :generateContent
    for gm_model in gemini_img_models:
        for modalities in (["TEXT", "IMAGE"], ["IMAGE"]):
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{gm_model}:generateContent?key={api_key}"
                payload = {
                    "contents": [{"parts": [{"text": f"Create a 16:9 photorealistic editorial corporate photograph: {image_prompt}"}]}],
                    "generationConfig": {"responseModalities": modalities},
                }
                resp = requests.post(url, json=payload, timeout=90)
                if resp.ok:
                    for cand in resp.json().get("candidates", []):
                        for part in cand.get("content", {}).get("parts", []):
                            inline = part.get("inlineData") or part.get("inline_data")
                            if inline and inline.get("data"):
                                img_bytes = base64.b64decode(inline["data"])
                                save_resized_jpg(img_bytes, out_path)
                                print(f"[ok] Imagem gerada via {gm_model}.")
                                return
                else:
                    print(f"[warn] {gm_model} ({modalities}) HTTP {resp.status_code}: {resp.text[:200]}")
            except Exception as exc:
                print(f"[warn] {gm_model} falhou: {exc}")

    queries = _build_photo_queries(out_path.stem, search_queries)

    # 3) Tenta Pexels (se PEXELS_API_KEY estiver configurada), Openverse e Wikimedia Commons
    if fetch_pexels_photo(out_path, queries):
        return
    if fetch_openverse_photo(out_path, out_path.stem, search_queries):
        return
    if fetch_wikimedia_photo(out_path, queries):
        return

    # 4) Último recurso: fallback local com Pillow
    print("[warn] Usando fallback local Pillow para gerar imagem de capa 1280x720.")
    create_fallback_cover(out_path, title_fallback, category_fallback)


def save_resized_jpg(raw_bytes: bytes, out_path: Path) -> None:
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = img.convert("RGB")
        target_w, target_h = 1280, 720
        src_ratio = rgb.width / rgb.height
        tgt_ratio = target_w / target_h
        if src_ratio > tgt_ratio:
            new_w = int(rgb.height * tgt_ratio)
            left = (rgb.width - new_w) // 2
            rgb = rgb.crop((left, 0, left + new_w, rgb.height))
        elif src_ratio < tgt_ratio:
            new_h = int(rgb.width / tgt_ratio)
            top = (rgb.height - new_h) // 2
            rgb = rgb.crop((0, top, rgb.width, top + new_h))
        rgb = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
        rgb.save(out_path, format="JPEG", quality=88, optimize=True)


def create_fallback_cover(out_path: Path, title: str, category: str) -> None:
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), "#0b132b")
    draw = ImageDraw.Draw(img)

    # Elementos graficos sutis na paleta Sentinela Diario
    draw.ellipse([920, -140, 1420, 360], fill="#112240")
    draw.ellipse([-120, 440, 380, 940], fill="#0f293a")
    draw.rectangle([80, 95, 118, 133], fill="#10b981")

    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    font_reg_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]

    def load_font(paths: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        for p in paths:
            if Path(p).exists():
                return ImageFont.truetype(p, size)
        return ImageFont.load_default()

    font_brand = load_font(font_paths, 28)
    font_cat = load_font(font_paths, 22)
    font_title = load_font(font_paths, 50)
    font_sub = load_font(font_reg_paths, 24)

    draw.text((134, 98), "SENTINELA DIÁRIO", fill="#ffffff", font=font_brand)
    draw.rounded_rectangle([80, 190, 80 + max(240, len(category) * 14 + 40), 236], radius=20, fill="#10b981")
    draw.text((102, 200), category.upper(), fill="#0b132b", font=font_cat)

    wrapped = textwrap.wrap(title, width=38)[:4]
    y = 280
    for line in wrapped:
        draw.text((80, y), line, fill="#f8fafc", font=font_title)
        y += 66

    draw.text((80, 610), "Guias práticos sobre Licitações, Contratos Públicos e Diários Oficiais", fill="#94a3b8", font=font_sub)
    img.save(out_path, format="JPEG", quality=90, optimize=True)


def render_section(sec: dict[str, Any]) -> str:
    parts = [f"      <h2>{html.escape(sec.get('h2', ''))}</h2>"]
    for p in sec.get("paragraphs", []):
        parts.append(f"      <p>{p}</p>")
    bullets = sec.get("bullets") or []
    if bullets:
        parts.append("      <ul>")
        for b in bullets:
            parts.append(f"        <li>{b}</li>")
        parts.append("      </ul>")
    numbered = sec.get("numbered") or []
    if numbered:
        parts.append("      <ol>")
        for n in numbered:
            parts.append(f"        <li>{n}</li>")
        parts.append("      </ol>")
    return "\n".join(parts)


def render_table(table: dict[str, Any]) -> str:
    headers = table.get("headers") or []
    rows = table.get("rows") or []
    if not headers or not rows:
        return ""
    th_html = "\n".join(f"              <th>{html.escape(h)}</th>" for h in headers)
    rows_html = []
    for row in rows:
        tds = "\n".join(f"              <td>{html.escape(str(cell))}</td>" for cell in row)
        rows_html.append(f"            <tr>\n{tds}\n            </tr>")
    return (
        '      <div class="table-wrap">\n'
        "        <table>\n"
        "          <thead>\n"
        "            <tr>\n"
        f"{th_html}\n"
        "            </tr>\n"
        "          </thead>\n"
        "          <tbody>\n"
        + "\n".join(rows_html)
        + "\n          </tbody>\n"
        "        </table>\n"
        "      </div>"
    )


def render_article_html(
    article: dict[str, Any],
    slug: str,
    now_brt: datetime,
    related_posts: list[dict[str, str]],
) -> str:
    iso_dt = now_brt.strftime("%Y-%m-%dT%H:%M:%S-03:00")
    pt_date = f"{now_brt.day} de {MESES_PT[now_brt.month - 1]} de {now_brt.year}"
    page_url = f"{BASE_URL}/blog/{slug}.html"
    img_url = f"{BASE_URL}/blog/img/{slug}.jpg"
    category = article.get("category", "Licitações e Contratos")
    read_min = int(article.get("reading_time_min", 5) or 5)

    faq_ld_entities = [
        {
            "@type": "Question",
            "name": faq["question"],
            "acceptedAnswer": {"@type": "Answer", "text": strip_html(faq["answer"]).strip()},
        }
        for faq in article.get("faqs", [])
    ]

    article_ld = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": article["h1"],
        "description": article["meta_description"],
        "image": img_url,
        "datePublished": iso_dt,
        "dateModified": iso_dt,
        "inLanguage": "pt-BR",
        "author": {"@type": "Organization", "name": "Sentinela Diário", "url": f"{BASE_URL}/"},
        "publisher": {
            "@type": "Organization",
            "name": "Sentinela Diário",
            "url": f"{BASE_URL}/",
            "logo": {"@type": "ImageObject", "url": f"{BASE_URL}/img/logo-512.png", "width": 512, "height": 512},
        },
        "mainEntityOfPage": {"@type": "WebPage", "@id": page_url},
    }
    breadcrumb_ld = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Início", "item": f"{BASE_URL}/"},
            {"@type": "ListItem", "position": 2, "name": "Blog", "item": f"{BASE_URL}/blog/"},
            {"@type": "ListItem", "position": 3, "name": article.get("breadcrumb_label", article["h1"])},
        ],
    }
    faq_ld = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": faq_ld_entities,
    }

    intro_html = "\n".join(f"      <p>{p}</p>" for p in article.get("intro_paragraphs", []))
    before_cta_html = "\n\n".join(render_section(s) for s in article.get("sections_before_cta", []))
    table_html = render_table(article.get("comparison_table") or {})
    after_cta_html = "\n\n".join(render_section(s) for s in article.get("sections_after_cta", []))

    faq_html_parts = ["      <h2>Perguntas frequentes</h2>"]
    for faq in article.get("faqs", []):
        faq_html_parts.append(f"      <h3>{html.escape(faq['question'])}</h3>")
        faq_html_parts.append(f"      <p>{faq['answer']}</p>")
    faq_html = "\n".join(faq_html_parts)

    conclusion_html = "\n".join(f"      <p>{p}</p>" for p in article.get("conclusion", []))
    related_html = "\n".join(
        f'        <a href="/blog/{r["filename"]}">→ {html.escape(r["title"])}</a>'
        for r in related_posts[:3]
    )

    utm_campaign = slug.replace("-", "_")

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(article["meta_title"])}</title>
  <meta name="description" content="{html.escape(article["meta_description"])}" />
  <meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1" />
  <link rel="canonical" href="{page_url}" />
  <link rel="icon" href="/favicon.ico?v=2" sizes="48x48" />
  <link rel="icon" type="image/svg+xml" href="/favicon.svg?v=2" />
  <link rel="icon" type="image/png" sizes="48x48" href="/favicon-48x48.png?v=2" />
  <link rel="icon" type="image/png" sizes="32x32" href="/favicon-32x32.png?v=2" />
  <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=2" />
  <meta name="theme-color" content="#0b132b" />

  <!-- Google Analytics 4 (GA4) -->
  <script async src="https://www.googletagmanager.com/gtag/js?id=G-MVX8KZ1RGF"></script>
  <script>
    window.dataLayer = window.dataLayer || [];
    function gtag(){{dataLayer.push(arguments);}}
    gtag('js', new Date());
    gtag('config', 'G-MVX8KZ1RGF');
  </script>

  <meta property="og:type" content="article" />
  <meta property="og:locale" content="pt_BR" />
  <meta property="og:site_name" content="Sentinela Diário" />
  <meta property="og:title" content="{html.escape(article["h1"])}" />
  <meta property="og:description" content="{html.escape(article["meta_description"])}" />
  <meta property="og:url" content="{page_url}" />
  <meta property="og:image" content="{img_url}" />
  <meta property="article:published_time" content="{iso_dt}" />
  <meta property="article:modified_time" content="{iso_dt}" />
  <meta property="article:section" content="{html.escape(category)}" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{html.escape(article["meta_title"])}" />
  <meta name="twitter:description" content="{html.escape(article["meta_description"])}" />
  <meta name="twitter:image" content="{img_url}" />

  <script type="application/ld+json">
{json.dumps(article_ld, ensure_ascii=False, indent=2)}
  </script>
  <script type="application/ld+json">
{json.dumps(breadcrumb_ld, ensure_ascii=False, indent=2)}
  </script>
  <script type="application/ld+json">
{json.dumps(faq_ld, ensure_ascii=False, indent=2)}
  </script>

  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet" />
  <style>
    :root {{ --navy: #0b132b; --slate: #475569; --muted: #64748b; --bg: #f8fafc; --border: #e2e8f0; --emerald: #10b981; --emerald-dark: #059669; }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif; color: var(--navy); background: var(--bg); line-height: 1.75; }}
    a {{ color: inherit; text-decoration: none; }}
    .container {{ max-width: 1040px; margin: 0 auto; padding: 0 24px; }}
    .article-wrap {{ max-width: 760px; margin: 0 auto; padding: 48px 24px 80px; }}
    header {{ position: sticky; top: 0; z-index: 40; background: rgba(255, 255, 255, 0.92); backdrop-filter: blur(10px); border-bottom: 1px solid var(--border); }}
    .nav {{ display: flex; align-items: center; justify-content: space-between; height: 70px; }}
    .brand {{ display: flex; align-items: center; gap: 10px; font-weight: 800; font-size: 1.15rem; letter-spacing: -0.02em; }}
    .brand-icon {{ width: 36px; height: 36px; border-radius: 10px; display: block; flex-shrink: 0; }}
    .nav-links {{ display: flex; align-items: center; gap: 28px; font-size: 0.93rem; font-weight: 500; color: var(--slate); }}
    .btn {{ display: inline-flex; align-items: center; justify-content: center; padding: 11px 20px; border-radius: 10px; font-weight: 600; font-size: 0.92rem; transition: all 0.18s ease; }}
    .btn-primary {{ background: var(--emerald); color: #fff; box-shadow: 0 8px 20px -6px rgba(16, 185, 129, 0.5); }}
    .btn-primary:hover {{ background: var(--emerald-dark); transform: translateY(-1px); }}
    .breadcrumb {{ font-size: 0.85rem; color: var(--muted); margin-bottom: 16px; }}
    .breadcrumb a:hover {{ color: var(--navy); text-decoration: underline; }}
    article h1 {{ font-size: clamp(1.75rem, 3.2vw, 2.4rem); line-height: 1.2; font-weight: 800; letter-spacing: -0.03em; margin-bottom: 14px; }}
    .meta-line {{ font-size: 0.88rem; color: var(--muted); margin-bottom: 24px; padding-bottom: 18px; border-bottom: 1px solid var(--border); }}
    .hero-img {{ margin-bottom: 28px; }}
    .hero-img img {{ width: 100%; height: auto; border-radius: 14px; border: 1px solid var(--border); display: block; }}
    .hero-img figcaption {{ font-size: 0.8rem; color: var(--muted); margin-top: 8px; }}
    article h2 {{ font-size: 1.4rem; font-weight: 800; margin: 34px 0 12px; letter-spacing: -0.02em; }}
    article h3 {{ font-size: 1.12rem; font-weight: 700; margin: 22px 0 8px; color: var(--navy); }}
    article p {{ color: #334155; margin-bottom: 16px; font-size: 1.02rem; text-align: justify; text-justify: inter-word; }}
    article p a {{ color: var(--emerald-dark); font-weight: 600; text-decoration: underline; text-underline-offset: 2px; }}
    article ul, article ol {{ margin: 0 0 20px 22px; color: #334155; }}
    article li {{ margin-bottom: 8px; text-align: justify; text-justify: inter-word; }}
    .table-wrap {{ overflow-x: auto; margin: 24px 0; border: 1px solid var(--border); border-radius: 12px; background: #fff; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.94rem; text-align: left; }}
    th, td {{ padding: 12px 16px; border-bottom: 1px solid var(--border); }}
    th {{ background: #f1f5f9; font-weight: 700; color: var(--navy); }}
    tr:last-child td {{ border-bottom: none; }}
    .callout {{ background: #fff; border: 1px solid var(--border); border-left: 4px solid var(--emerald); border-radius: 12px; padding: 22px 24px; margin: 28px 0; }}
    .callout strong {{ display: block; margin-bottom: 6px; font-size: 1.04rem; }}
    .callout p {{ margin-bottom: 14px; font-size: 0.95rem; }}
    .cta-box {{ background: var(--navy); color: #fff; border-radius: 18px; padding: 32px; margin-top: 40px; }}
    .cta-box h3 {{ font-size: 1.35rem; margin-bottom: 8px; color: #fff; }}
    .cta-box p {{ color: #cbd5e1; margin-bottom: 18px; font-size: 0.96rem; }}
    .related {{ margin-top: 40px; padding-top: 24px; border-top: 1px solid var(--border); }}
    .related h3 {{ font-size: 1.05rem; margin-bottom: 12px; }}
    .related a {{ color: var(--emerald-dark); font-weight: 600; display: block; margin-bottom: 8px; }}
    footer {{ padding: 32px 0; border-top: 1px solid var(--border); color: var(--muted); font-size: 0.86rem; }}
    .footer-inner {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }}
    @media (max-width: 760px) {{ .nav-links {{ display: none; }} }}
  </style>
</head>
<body>
  <header>
    <div class="container nav">
      <a href="/" class="brand"><img src="/img/logo-mark.svg" alt="Sentinela Diário" class="brand-icon" width="36" height="36" /><span>Sentinela Diário</span></a>
      <nav class="nav-links">
        <a href="/#como-funciona">Como funciona</a>
        <a href="/#monitoramento">O que monitoramos</a>
        <a href="/blog/">Blog</a>
      </nav>
      <a href="/#teste-gratis" class="btn btn-primary">Testar 15 dias grátis</a>
    </div>
  </header>

  <main class="article-wrap">
    <nav class="breadcrumb" aria-label="Breadcrumb">
      <a href="/">Início</a> › <a href="/blog/">Blog</a> › {html.escape(article.get("breadcrumb_label", article["h1"]))}
    </nav>

    <article>
      <h1>{html.escape(article["h1"])}</h1>
      <div class="meta-line">Publicado em {pt_date} • Leitura: {read_min} min • {html.escape(category)}</div>

      <figure class="hero-img">
        <img src="/blog/img/{slug}.jpg" alt="{html.escape(article.get("image_alt", article["h1"]))}" width="1280" height="720" loading="eager" fetchpriority="high" />
        <figcaption>{html.escape(article.get("image_caption", ""))}</figcaption>
      </figure>

{intro_html}

{before_cta_html}

{table_html}

      <div class="callout">
        <strong>Quer receber no WhatsApp sempre que o seu CNPJ aparecer no Diário Oficial?</strong>
        <p>O Sentinela Diário lê os Diários Oficiais todos os dias e envia o resumo com página, contrato e valor direto no seu WhatsApp e e-mail.</p>
        <a href="/?utm_source=blog&utm_medium=cta_meio&utm_campaign={utm_campaign}#teste-gratis" class="btn btn-primary">Teste grátis aqui</a>
      </div>

{after_cta_html}

{faq_html}

      <h2>Conclusão</h2>
{conclusion_html}

      <div class="cta-box">
        <h3>Quer receber no WhatsApp sempre que o seu CNPJ aparecer no Diário Oficial?</h3>
        <p>Cadastre seu CNPJ em menos de 1 minuto e receba os próximos alertas de publicação gratuitamente por 15 dias.</p>
        <a href="/?utm_source=blog&utm_medium=cta_fim&utm_campaign={utm_campaign}#teste-gratis" class="btn btn-primary">Teste grátis aqui</a>
      </div>

      <div class="related">
        <h3>Leia também</h3>
{related_html}
      </div>
    </article>
  </main>

  <footer>
    <div class="container footer-inner">
      <span>© {now_brt.year} Sentinela Diário — Monitoramento de Diários Oficiais.</span>
      <div style="display:flex; flex-wrap:wrap; gap:18px;">
        <a href="/">Página inicial</a>
        <a href="/blog/">Blog</a>
        <a href="/sobre.html">Sobre</a>
        <a href="/contato.html">Contato</a>
        <a href="/privacidade.html">Privacidade</a>
        <a href="/termos.html">Termos de Uso</a>
        <a href="/#teste-gratis">Teste grátis</a>
      </div>
    </div>
  </footer>
  <script defer src="/cookies.js"></script>
</body>
</html>
"""


def update_blog_index(article: dict[str, Any], slug: str) -> None:
    content = BLOG_INDEX_PATH.read_text(encoding="utf-8")
    marker = '<div class="posts-grid">'
    if marker not in content:
        raise RuntimeError("Marcador '<div class=\"posts-grid\">' não encontrado em blog/index.html")

    read_min = int(article.get("reading_time_min", 5) or 5)
    category = html.escape(article.get("category", "Licitações e Contratos"))
    card_html = f"""
          <article class="post-card">
            <a href="/blog/{slug}.html">
              <img class="post-thumb" src="/blog/img/{slug}.jpg" alt="{html.escape(article.get("image_alt", article["h1"]))}" width="1280" height="720" loading="eager" />
            </a>
            <div class="post-body">
              <div>
                <div class="post-meta">{category} • {read_min} min de leitura</div>
                <h2><a href="/blog/{slug}.html">{html.escape(article["h1"])}</a></h2>
                <p>{html.escape(article["excerpt"])}</p>
              </div>
              <a class="read-more" href="/blog/{slug}.html">Ler artigo completo →</a>
            </div>
          </article>"""

    updated = content.replace(marker, marker + "\n" + card_html, 1)
    BLOG_INDEX_PATH.write_text(updated, encoding="utf-8")


def update_sitemap(slug: str, today_iso: str) -> None:
    content = SITEMAP_PATH.read_text(encoding="utf-8")
    new_url = f"{BASE_URL}/blog/{slug}.html"
    if new_url in content:
        return

    # Atualiza lastmod da pagina /blog/
    content = re.sub(
        r"(<loc>https://sentineladiario\.com/blog/</loc>\s*<lastmod>)(.*?)(</lastmod>)",
        rf"\g<1>{today_iso}\g<3>",
        content,
        count=1,
    )

    entry = f"""  <url>
    <loc>{new_url}</loc>
    <lastmod>{today_iso}</lastmod>
    <changefreq>monthly</changefreq>
    <priority>0.8</priority>
  </url>
</urlset>"""
    content = content.replace("</urlset>", entry, 1)
    SITEMAP_PATH.write_text(content, encoding="utf-8")


def main() -> int:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("ERRO: variável de ambiente GEMINI_API_KEY não definida.", file=sys.stderr)
        return 1

    models_to_try = pick_text_models(api_key)
    now_brt = datetime.now(BRT)
    today_iso = now_brt.strftime("%Y-%m-%d")

    existing_posts = load_existing_posts()
    history = load_history(existing_posts)
    existing_slugs = {p["slug"] for p in existing_posts} | {h["slug"] for h in history}
    existing_titles = [h["title"] for h in history]
    titles_lower = " ".join(existing_titles).lower()

    candidate_topics = [
        t for t in RECURRING_TOPICS
        if not any(word in titles_lower for word in slugify(t).split("-")[:3] if len(word) > 4)
    ] or RECURRING_TOPICS

    print(f"[info] Artigos existentes: {len(existing_posts)} | Modelos candidatos: {models_to_try[:5]}...")
    article = call_gemini_json(api_key, build_generation_prompt(existing_titles, candidate_topics), models_to_try)

    wc = article_word_count(article)
    print(f"[info] Contagem inicial de palavras: {wc}")
    for attempt in range(1, 3):
        if MIN_WORDS <= wc <= MAX_WORDS:
            break
        print(f"[info] Ajustando tamanho do artigo (tentativa {attempt}, atual={wc})...")
        article = call_gemini_json(api_key, build_length_adjustment_prompt(article, wc), models_to_try)
        wc = article_word_count(article)
        print(f"[info] Nova contagem de palavras: {wc}")

    if not (MIN_WORDS <= wc <= MAX_WORDS):
        print(f"[warn] Contagem final ({wc}) ficou levemente fora de {MIN_WORDS}-{MAX_WORDS}, prosseguindo.")

    base_slug = slugify(article.get("slug") or article["h1"])
    slug = base_slug
    suffix = 2
    while slug in existing_slugs or (BLOG_DIR / f"{slug}.html").exists():
        slug = f"{base_slug}-{suffix}"
        suffix += 1

    img_path = BLOG_IMG_DIR / f"{slug}.jpg"
    generate_cover_image(
        api_key=api_key,
        image_prompt=article.get("image_prompt", article["h1"]),
        out_path=img_path,
        title_fallback=article["h1"],
        category_fallback=article.get("category", "Licitações"),
        search_queries=article.get("image_search_queries") or [],
    )

    html_out = render_article_html(article, slug, now_brt, existing_posts)
    article_path = BLOG_DIR / f"{slug}.html"
    article_path.write_text(html_out, encoding="utf-8")

    update_blog_index(article, slug)
    update_sitemap(slug, today_iso)

    history.insert(
        0,
        {
            "slug": slug,
            "title": article["h1"],
            "topic": article.get("topic_summary", article["h1"]),
            "word_count": wc,
            "published_at": today_iso,
        },
    )
    save_history(history)

    print(f"[ok] Artigo publicado: blog/{slug}.html ({wc} palavras)")
    print(f"[ok] Imagem gerada: blog/img/{slug}.jpg")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
