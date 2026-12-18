from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
from collections import OrderedDict
from typing import Literal

import pytesseract
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image, ImageEnhance, ImageFilter, ImageOps
from starlette.concurrency import run_in_threadpool

MAX_UPLOAD_BYTES = 1024 * 1024 * 1024

APP = FastAPI(title="StudyForge API", version="2.0")

APP.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def find_tesseract() -> str | None:
    executable = shutil.which("tesseract")
    if executable:
        return executable

    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return None


TESSERACT = find_tesseract()
if TESSERACT:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT

OCR_CACHE: OrderedDict[bytes, str] = OrderedDict()
OCR_CACHE_MAX_ENTRIES = 24
OCR_CACHE_MAX_TEXT_LENGTH = 100_000


STOP_WORDS = {
    "the", "and", "that", "with", "from", "this", "these", "those", "have",
    "has", "were", "was", "are", "is", "its", "into", "about", "because",
    "which", "than", "then", "when", "where", "for", "but", "not", "also",
    "can", "could", "would", "should", "will", "a", "an", "of", "to", "in",
    "on", "by", "as", "or", "at", "be", "they", "their",
}


def clean_text(text: str) -> str:
    text = text.replace("\r", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[_|]{2,}", "", text)
    return text.strip()


def split_facts(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text)
    sentences = re.split(r"(?<=[.!?])\s+", text)
    facts = []
    for sentence in sentences:
        sentence = sentence.strip()
        if 24 <= len(sentence) <= 260:
            facts.append(sentence)
    return list(dict.fromkeys(facts))[:100]


def keywords(sentence: str) -> list[str]:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9-]{3,}", sentence)
    unique = []
    for word in words:
        lower = word.lower()
        if lower not in STOP_WORDS and lower not in {item.lower() for item in unique}:
            unique.append(word)
    return sorted(unique, key=len, reverse=True)[:8]


def make_question(fact: str, index: int, question_type: str, difficulty: str) -> dict:
    terms = keywords(fact)
    main_term = terms[0] if terms else "the main concept"

    if question_type == "mcq":
        if difficulty == "easy":
            prompt = f"Which concept is directly associated with this statement?\n“{fact}”"
        elif difficulty == "hard":
            prompt = f"Analyze the statement below and select the best supported answer.\n“{fact}”"
        else:
            prompt = f"According to the study material, which answer is most closely related?\n“{fact}”"

        options = [
            main_term,
            "A different principle",
            "An unrelated exception",
            "The opposite outcome",
        ]
        return {"type": "Multiple choice", "prompt": prompt, "options": options, "answer": main_term}

    if question_type == "truefalse":
        is_true = index % 2 == 0
        prompt = fact if is_true else f"This statement is incorrect: {fact}"
        return {"type": "True / False", "prompt": prompt, "answer": "True" if is_true else "False"}

    if question_type == "long":
        return {
            "type": "Long answer",
            "prompt": f"Explain the idea below in detail and support your explanation with examples.\n“{fact}”",
            "answer": "Include the central idea, a clear explanation, and relevant examples from the source.",
        }

    return {
        "type": "Short answer",
        "prompt": f"In one or two sentences, explain the importance of “{main_term}” in the source.",
        "answer": fact,
    }


def extract_image_text(image_bytes: bytes) -> str:
    if not TESSERACT:
        raise RuntimeError(
            "Tesseract OCR is not installed. Install it from https://tesseract-ocr.github.io/"
        )
    image = Image.open(io.BytesIO(image_bytes))
    image = ImageOps.exif_transpose(image)
    image.thumbnail((2600, 2600), Image.Resampling.LANCZOS)
    image = ImageOps.grayscale(image)
    image = ImageOps.autocontrast(image)
    image = ImageEnhance.Contrast(image).enhance(1.25)
    image = image.filter(ImageFilter.SHARPEN)
    return pytesseract.image_to_string(image, lang="eng")


def cached_image_text(image_bytes: bytes) -> str:
    digest = hashlib.sha256(image_bytes).digest()
    if digest in OCR_CACHE:
        OCR_CACHE.move_to_end(digest)
        return OCR_CACHE[digest]

    text = extract_image_text(image_bytes)
    if len(text) <= OCR_CACHE_MAX_TEXT_LENGTH:
        OCR_CACHE[digest] = text
        if len(OCR_CACHE) > OCR_CACHE_MAX_ENTRIES:
            OCR_CACHE.popitem(last=False)
    return text


@APP.get("/api/health")
def health():
    return {"status": "ok", "ocr": bool(TESSERACT)}


@APP.post("/api/generate")
async def generate(
    count: int = Form(10),
    types: str = Form("mcq,short,truefalse"),
    difficulty: Literal["easy", "medium", "hard"] = Form("medium"),
    include_answers: bool = Form(True),
    mcq_count: int = Form(0),
    short_count: int = Form(0),
    truefalse_count: int = Form(0),
    long_count: int = Form(0),
    text: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    pattern: str = Form(""),
    pattern_file: UploadFile | None = File(default=None),
):
    count = max(1, min(count, 50))
    selected_types = [
        *(["mcq"] * max(0, mcq_count)),
        *(["short"] * max(0, short_count)),
        *(["truefalse"] * max(0, truefalse_count)),
        *(["long"] * max(0, long_count)),
    ]

    if selected_types:
        count = len(selected_types)
    else:
        selected_types = [item for item in types.split(",") if item] or ["mcq"]

    count = max(1, min(count, 50))
    if len(selected_types) > 50:
        return {"error": "Maximum total is 50 questions."}

    extracted_parts = [text.strip()]
    total_upload_bytes = 0
    for upload in files:
        if not upload.content_type or not upload.content_type.startswith("image/"):
            continue
        try:
            image_bytes = await upload.read()
            total_upload_bytes += len(image_bytes)
            if total_upload_bytes > MAX_UPLOAD_BYTES:
                return {"error": "The 1 GB total upload limit was exceeded."}
            extracted_parts.append(await run_in_threadpool(cached_image_text, image_bytes))
        except Exception as exc:
            return {
                "error": str(exc),
                "detail": f"Could not read {upload.filename}",
            }

    pattern_parts = [pattern.strip()]
    if pattern_file:
        if not pattern_file.content_type or not pattern_file.content_type.startswith("image/"):
            return {"error": "The exam pattern must be an image."}
        try:
            pattern_bytes = await pattern_file.read()
            if len(pattern_bytes) > MAX_UPLOAD_BYTES:
                return {"error": "The pattern image exceeds 1 GB."}
            pattern_parts.append(extract_image_text(pattern_bytes))
        except Exception as exc:
            return {
                "error": str(exc),
                "detail": "Could not read the exam pattern image",
            }

    clean_pattern = clean_text("\n".join(part for part in pattern_parts if part))

    combined = clean_text("\n\n".join(part for part in extracted_parts if part))
    facts = split_facts(combined)

    if len(combined) < 20:
        return {"error": "Add photos or paste at least 20 characters of study material."}

    if not facts:
        facts = [combined[i:i + 220] for i in range(0, len(combined), 220)][:count]

    questions = []
    for index in range(count):
        question_type = selected_types[index % len(selected_types)]
        fact = facts[index % len(facts)]
        questions.append(make_question(fact, index, question_type, difficulty))

    return {
        "title": f"{count}-Question Study Paper",
        "source_text": combined,
        "pattern": clean_pattern,
        "difficulty": difficulty,
        "include_answers": include_answers,
        "questions": questions,
    }


@APP.post("/api/ask")
async def ask_chapter(
    question: str = Form(...),
    text: str = Form(""),
    files: list[UploadFile] = File(default=[]),
):
    extracted_parts = [text.strip()]
    total_upload_bytes = 0

    for upload in files:
        if not upload.content_type or not upload.content_type.startswith("image/"):
            continue
        try:
            image_bytes = await upload.read()
            total_upload_bytes += len(image_bytes)
            if total_upload_bytes > MAX_UPLOAD_BYTES:
                return {"error": "The 1 GB total upload limit was exceeded."}
            extracted_parts.append(await run_in_threadpool(cached_image_text, image_bytes))
        except Exception as exc:
            return {"error": str(exc), "detail": f"Could not read {upload.filename}"}

    chapter = clean_text("\n\n".join(part for part in extracted_parts if part))
    if len(chapter) < 20:
        return {"error": "Upload chapter photos or paste chapter text before asking a doubt."}

    question_words = [
        term.lower()
        for term in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]{2,}", question)
    ]
    question_terms = set(question_words) - {
        *STOP_WORDS,
        "what", "define", "meaning", "definition", "explain", "describe",
    }
    candidates = [
        item.strip()
        for item in re.split(r"(?<=[.!?])\s+|\n+", chapter)
        if len(item.strip()) >= 12
    ]

    is_definition_question = bool(
        re.search(r"\b(what is|what are|define|meaning of|definition of)\b", question, re.I)
    )
    topic_words = list(dict.fromkeys(word for word in question_words if word in question_terms))
    topic_pattern = r"\s+".join(re.escape(word) for word in topic_words)
    scored = []
    direct_definitions = []
    if topic_pattern:
        definition_pattern = re.compile(
            rf"\b{topic_pattern}\b\s+(?:is|are|means|refers\s+to|consists\s+of|"
            r"comprises|is\s+made\s+up\s+of)\b",
            re.I,
        )
        for candidate in candidates:
            match = definition_pattern.search(candidate)
            if not match:
                continue
            definition = candidate[match.start():].strip()
            definition = re.sub(
                r",\s+(?:The|This|These|They|It|Which|And|But|Because)\b.*$",
                "",
                definition,
            ).strip(" ,;:")
            if len(definition) < 12:
                continue
            candidate_terms = set(re.findall(r"[A-Za-z0-9]+", definition.lower()))
            score = len(question_terms.intersection(candidate_terms)) * 10 + 40
            if re.search(r"\b(mixture|made up|consists|comprises|defined)\b", definition, re.I):
                score += 25
            if len(definition) > 220:
                score -= 10
            direct_definitions.append((score, definition))

    if is_definition_question and direct_definitions:
        direct_definitions.sort(key=lambda item: item[0], reverse=True)
        answer = direct_definitions[0][1]
        answer = answer[0].upper() + answer[1:]
    else:
        for candidate in candidates:
            candidate_terms = set(re.findall(r"[A-Za-z0-9]+", candidate.lower()))
            matched_terms = question_terms.intersection(candidate_terms)
            if not matched_terms:
                continue
            score = len(matched_terms) * 10
            if len(candidate) < 40:
                score -= 5
            if len(candidate) > 260:
                score -= 8
            scored.append((score, candidate))

    if not (is_definition_question and direct_definitions) and scored:
        scored.sort(key=lambda item: item[0], reverse=True)
        best = []
        seen = set()
        for _, candidate in scored:
            normalized_candidate = candidate.lower()
            if normalized_candidate not in seen:
                best.append(candidate)
                seen.add(normalized_candidate)
            if len(best) == 3:
                break

        answer = "Based on the chapter:\n\n" + "\n\n".join(best)
    elif not (is_definition_question and direct_definitions):
        normalized_question = re.sub(r"[^a-z0-9]+", " ", question.lower()).strip()
        general_definitions = {
            "air": (
                "Air is a mixture of gases that surrounds Earth. "
                "It mainly contains nitrogen and oxygen, with small amounts of other gases and water vapour."
            ),
            "atmosphere": (
                "The atmosphere is the layer of gases that surrounds Earth. "
                "It protects living things and helps keep the planet's temperature suitable for life."
            ),
        }
        fallback_topic = next(
            (topic for topic in general_definitions if re.search(rf"\b{topic}\b", normalized_question)),
            None,
        )
        if is_definition_question and fallback_topic:
            answer = (
                "General definition:\n\n"
                f"{general_definitions[fallback_topic]}"
                "\n\nThe chapter OCR did not contain a complete definition."
            )
        else:
            answer = (
                "I could not find a clear definition or explanation for this topic in the chapter text. "
                "Try re-uploading a page that includes a complete explanation."
            )

    return {"answer": answer, "source_text": chapter}


