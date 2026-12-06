#!/usr/bin/env python3
"""Local Faster-Whisper transcription, channel classifier, topic segmenter, and SEO generator."""
import json
import math
import re
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.io import wavfile


STOPWORDS_ES = {
    "de", "la", "que", "el", "en", "y", "a", "los", "del", "se", "las", "por", "un",
    "para", "con", "no", "una", "su", "al", "lo", "como", "más", "pero", "sus", "le",
    "ya", "o", "este", "sí", "porque", "esta", "entre", "cuando", "muy", "sin", "sobre",
    "también", "me", "hasta", "hay", "donde", "quien", "desde", "todo", "nos", "durante",
    "todos", "uno", "les", "ni", "contra", "otros", "ese", "eso", "ante", "ellos", "e",
    "esto", "mí", "antes", "algunos", "qué", "unos", "yo", "otro", "otras", "otra", "él",
    "tanto", "esa", "estos", "mucho", "quienes", "nada", "muchos", "cual", "poco", "ella",
    "estar", "estas", "algunas", "algo", "nosotros", "mi", "mis", "tú", "te", "ti", "tu",
    "tus", "ellas", "nosotras", "vosotros", "vosotras", "os", "mío", "mía", "míos", "mías",
    "bueno", "entonces", "digamos", "acá", "ahí", "así", "vamos", "hacer", "puede", "tener",
    "estamos", "tiene", "tienen", "cosa", "cosas", "tema", "gente", "ver", "voy", "estoy",
    "son", "está", "están", "era", "fue", "ser", "va", "van", "bien", "más", "menos", "ahora",
}


def extract_wav_16k(video_path: Path, out_wav: Path) -> Path:
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    if not out_wav.exists():
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", str(out_wav)],
            check=True, capture_output=True,
        )
    return out_wav


def transcribe_video(video_path: Path, out_json: Path, cfg: dict) -> Dict[str, Any]:
    """Transcribe locally with Faster-Whisper (no external AI credits)."""
    if out_json.exists():
        return json.loads(out_json.read_text(encoding="utf-8"))

    from faster_whisper import WhisperModel

    tcfg = cfg["transcription"]
    wav_path = out_json.with_suffix(".16k.wav")
    extract_wav_16k(video_path, wav_path)

    sr, raw = wavfile.read(str(wav_path))
    audio_np = raw.astype(np.float32) / 32768.0
    model = WhisperModel(
        tcfg.get("model_size", "tiny"),
        device="cpu",
        compute_type=tcfg.get("compute_type", "int8"),
    )
    segments, info = model.transcribe(
        audio_np,
        language=tcfg.get("language", "es"),
        beam_size=int(tcfg.get("beam_size", 1)),
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=400),
    )
    segs = [
        {"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
        for s in segments if s.text.strip()
    ]
    data = {"file": video_path.name, "duration": round(info.duration, 2), "segments": segs}
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    wav_path.unlink(missing_ok=True)
    return data


def classify_channel(transcript: Dict[str, Any], cfg: dict, calendar_channel: Optional[str]) -> Dict[str, Any]:
    """Classify recording into 'finanzas' or 'ia' based on real content and verify against calendar."""
    full_text = " ".join(s["text"] for s in transcript["segments"]).lower()
    scores = {}
    hits = {}
    for ch_key, ch_cfg in cfg["channels"].items():
        ch_hits = {}
        total = 0
        for kw in ch_cfg["keywords"]:
            cnt = len(re.findall(r"\b" + re.escape(kw.lower()) + r"\b", full_text))
            if cnt > 0:
                ch_hits[kw] = cnt
                total += cnt
        scores[ch_key] = total
        hits[ch_key] = ch_hits

    fin_s = scores.get("finanzas", 0)
    ia_s = scores.get("ia", 0)
    if fin_s == 0 and ia_s == 0:
        detected = calendar_channel or "finanzas"
        confidence = 0.0
    elif fin_s >= ia_s:
        detected = "finanzas"
        confidence = fin_s / max(fin_s + ia_s, 1)
    else:
        detected = "ia"
        confidence = ia_s / max(fin_s + ia_s, 1)

    mismatch = None
    if calendar_channel and detected != calendar_channel and confidence >= 0.65 and max(fin_s, ia_s) >= 8:
        cal_name = cfg["channels"][calendar_channel]["display_name"]
        det_name = cfg["channels"][detected]["display_name"]
        mismatch = (
            f"El calendario indica '{cal_name}', pero el contenido detectado ({int(confidence*100)}%) "
            f"corresponde a '{det_name}'. Confirmá a qué canal pertenece antes de editar/subir."
        )

    return {
        "detected_channel": detected,
        "display_name": cfg["channels"][detected]["display_name"],
        "calendar_channel": calendar_channel,
        "scores": scores,
        "confidence": round(confidence, 3),
        "top_hits": sorted(hits[detected].items(), key=lambda x: x[1], reverse=True)[:8],
        "mismatch_warning": mismatch,
    }


def _tokenize(text: str) -> List[str]:
    words = re.findall(r"[a-záéíóúñü]{3,}", text.lower())
    return [w for w in words if w not in STOPWORDS_ES]


def _cosine(c1: Counter, c2: Counter) -> float:
    if not c1 or not c2:
        return 0.0
    inter = set(c1) & set(c2)
    num = sum(c1[k] * c2[k] for k in inter)
    den = math.sqrt(sum(v * v for v in c1.values())) * math.sqrt(sum(v * v for v in c2.values()))
    return num / den if den else 0.0


def _pick_hook(segs: List[Dict], start_sec: float, end_sec: float) -> Tuple[Optional[float], Optional[float]]:
    """Find a punchy natural question or strong statement within the first 35% of the segment."""
    window_end = start_sec + min(180.0, (end_sec - start_sec) * 0.35)
    best = None
    best_score = -1
    for s in segs:
        if s["start"] < start_sec + 5.0 or s["end"] > window_end:
            continue
        txt = s["text"]
        dur = s["end"] - s["start"]
        if dur < 2.2 or dur > 8.5 or len(txt.split()) < 6:
            continue
        score = 0
        if "?" in txt or "¿" in txt:
            score += 3
        if any(k in txt.lower() for k in ["importante", "cuidado", "oportunidad", "problema", "gratis", "dólares", "bitcoin", "clave", "riesgo"]):
            score += 2
        if score > best_score:
            best_score = score
            best = (s["start"], s["end"])
    return best if best else (None, None)


def segment_topics(transcript: Dict[str, Any], channel_info: Dict[str, Any], max_topics: int = 5) -> List[Dict[str, Any]]:
    """Segment transcript into 1-5 coherent topics using lexical-cohesion boundary detection."""
    segs = transcript["segments"]
    dur = float(transcript["duration"])
    if not segs or dur <= 0:
        return []

    # Build 60-second windows
    win_sec = 60.0
    n_wins = max(1, int(math.ceil(dur / win_sec)))
    windows = [Counter() for _ in range(n_wins)]
    win_texts = [[] for _ in range(n_wins)]
    for s in segs:
        w_idx = min(n_wins - 1, int(s["start"] // win_sec))
        windows[w_idx].update(_tokenize(s["text"]))
        win_texts[w_idx].append(s["text"])

    # If short recording (< 12 min), keep as 1 coherent video
    if dur < 720:
        boundaries = [0.0, dur]
    else:
        # Compute similarity drop between consecutive 2-minute rolling blocks
        drops = []
        for i in range(3, n_wins - 3):
            left = windows[i - 2] + windows[i - 1]
            right = windows[i] + windows[i + 1]
            sim = _cosine(left, right)
            drops.append((sim, i * win_sec))
        drops.sort(key=lambda x: x[0])

        target_splits = min(max_topics - 1, max(1, int(dur // 900)))
        chosen = []
        min_gap = 240.0  # At least 4 minutes per topic to avoid choppy fragments
        for sim, t in drops:
            if len(chosen) >= target_splits:
                break
            if all(abs(t - c) >= min_gap for c in chosen) and t >= 180.0 and (dur - t) >= 180.0:
                chosen.append(t)
        chosen.sort()

        # Snap each boundary to the nearest natural sentence end so we NEVER cut mid-explanation
        snapped = [segs[0]["start"]]
        for t in chosen:
            nearest = min(segs, key=lambda s: abs(s["end"] - t))
            snapped.append(nearest["end"])
        snapped.append(segs[-1]["end"])
        boundaries = snapped

    topics = []
    for idx in range(len(boundaries) - 1):
        st, en = boundaries[idx], boundaries[idx + 1]
        if en - st < 90.0:
            continue
        seg_slice = [s for s in segs if s["start"] >= st - 0.5 and s["end"] <= en + 0.5]
        words = Counter()
        for s in seg_slice:
            words.update(_tokenize(s["text"]))
        top_kw = [w for w, _ in words.most_common(6)]
        topic_name = " / ".join(w.capitalize() for w in top_kw[:3]) if top_kw else f"Bloque {idx + 1}"
        hook_s, hook_e = _pick_hook(seg_slice, st, en)

        seo = generate_seo_metadata(
            topic_name=topic_name,
            top_keywords=top_kw,
            channel_key=channel_info["detected_channel"],
            channel_display=channel_info["display_name"],
            duration_sec=en - st,
        )
        topics.append({
            "segment_index": len(topics) + 1,
            "topic_name": topic_name,
            "start_sec": round(st, 2),
            "end_sec": round(en, 2),
            "duration_sec": round(en - st, 2),
            "hook_start_sec": hook_s,
            "hook_end_sec": hook_e,
            "keywords": top_kw,
            "seo": seo,
        })
    return topics


def generate_seo_metadata(
    topic_name: str,
    top_keywords: List[str],
    channel_key: str,
    channel_display: str,
    duration_sec: float,
) -> Dict[str, Any]:
    """Generate grounded, responsible Spanish YouTube SEO metadata without clickbait."""
    clean_topic = topic_name.replace(" / ", ", ")
    if channel_key == "finanzas":
        title = f"{clean_topic}: análisis y claves prácticas"[:95]
        disclaimer = (
            "\n\nAviso responsable: Este contenido tiene fines estrictamente educativos e informativos. "
            "No constituye asesoramiento financiero ni recomendación de inversión."
        )
        hashtags = "#FinanzasPersonales #Inversiones #Emprendimiento"
    else:
        title = f"{clean_topic}: guía práctica con IA"[:95]
        disclaimer = ""
        hashtags = "#InteligenciaArtificial #IA #Automatizacion"

    mins = max(1, int(round(duration_sec / 60)))
    description = (
        f"Extracto editado de nuestra transmisión en vivo de {channel_display} ({mins} min).\n\n"
        f"En este video analizamos en profundidad: {clean_topic}, con ejemplos reales y criterio práctico "
        f"para que puedas aplicarlo hoy mismo.\n\n"
        f"Temas cubiertos: {', '.join(top_keywords[:6]) if top_keywords else clean_topic}."
        f"{disclaimer}\n\n"
        f"{hashtags}"
    )
    tags = list(dict.fromkeys([k for k in top_keywords[:10]] + [channel_display.lower(), "en vivo", "español"]))
    return {"title": title, "description": description, "tags": tags}
