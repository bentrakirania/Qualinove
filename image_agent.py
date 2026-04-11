# -*- coding: utf-8 -*-
"""
image_agent.py
==============
Intelligent image analysis agent built with LangGraph.

Flow: START -> decide -> run -> END

Tools:
  - describe_image         : LLM natural language description
  - extract_text_from_image: OCR via easyocr (pure Python, no binary needed)
  - detect_objects         : PIL metadata + LLM label list
"""

from __future__ import annotations

import json
import re
import sys
import traceback
from io import BytesIO
from typing import Any, Dict, List

# Force UTF-8 stdout so print() never crashes on Windows cp1252
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from openai import OpenAI
from langgraph.graph import StateGraph, START, END
from typing_extensions import TypedDict

# -----------------------------------------------------------------
# 1.  LLM
# -----------------------------------------------------------------

client = OpenAI(
    api_key="sk-2b35d13282404b80b68cb9104273d435",
    base_url="https://tokenfactory.esprit.tn/api",
)
MODEL = "hosted_vllm/Llama-3.1-70B-Instruct"


def llm_call(prompt: str) -> str:
    """Send a prompt to the LLM and return the text response."""
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
    )
    return resp.choices[0].message.content.strip()


# -----------------------------------------------------------------
# 2.  Tools
# -----------------------------------------------------------------

def describe_image(image_bytes: bytes) -> str:
    """
    Image description using Llava-1.5-7b via tokenfactory endpoint.
    """
    try:
        import base64
        print("[agent] describe_image -> Step 1: Llava visual understanding ...")
        
        # Convert image to base64
        base64_image = base64.b64encode(image_bytes).decode('utf-8')
        
        response = client.chat.completions.create(
            model="hosted_vllm/llava-1.5-7b-hf",
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Décris cette image en détail en français. Sois précis et naturel."},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{base64_image}"
                            }
                        }
                    ]
                }
            ],
            temperature=0,
            max_tokens=300
        )
        
        description = response.choices[0].message.content.strip()
        print(f"[agent] describe_image -> Llava output: {description[:100]}...")

        return description

    except Exception as exc:
        traceback.print_exc()
        return f"[describe_image error]: {exc}"


def extract_text_from_image(image_bytes: bytes) -> str:
    """OCR via easyocr - pure Python, no system binary required."""
    try:
        import easyocr
        import numpy as np
        from PIL import Image as _PIL

        print("[agent] extract_text_from_image -> running easyocr ...")
        img = _PIL.open(BytesIO(image_bytes)).convert("RGB")
        img_array = np.array(img)

        reader = easyocr.Reader(["fr", "en"], gpu=False, verbose=False)
        results = reader.readtext(img_array, detail=0)
        text = "\n".join(results).strip()
        return text if text else "[Aucun texte detecte par OCR]"
    except ImportError:
        return "[easyocr non installe - pip install easyocr]"
    except Exception as exc:
        traceback.print_exc()
        return f"[OCR error]: {exc}"


def detect_objects(image_bytes: bytes) -> List[str]:
    """Object detection using YOLOv8."""
    print("[agent] detect_objects -> running YOLOv8 ...")
    try:
        from ultralytics import YOLO
        from PIL import Image as _PIL
        from io import BytesIO
        
        # Load YOLOv8 medium model (downloads automatically if missing)
        model = YOLO("yolov8m.pt")
        
        # Load image from bytes
        img = _PIL.open(BytesIO(image_bytes)).convert("RGB")
        
        # Resize to 1024x1024 for higher resolution inference
        img = img.resize((1024, 1024))
        
        # Run detection
        results = model(img)
        
        detected_objects = set()
        for result in results:
            for box in result.boxes:
                conf = float(box.conf[0])
                # Filter boxes with confidence < 0.25 (lowered from strict 0.5)
                if conf >= 0.25:
                    cls_id = int(box.cls[0])
                    name = model.names[cls_id]
                    detected_objects.add(f"{name} ({conf*100:.0f}%)")
                    
        return list(detected_objects)
    except ImportError:
        return ["[ultralytics non installe - pip install ultralytics]"]
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return [f"[detect_objects error]: {exc}"]


# -----------------------------------------------------------------
# 3.  LangGraph State
# -----------------------------------------------------------------

class State(TypedDict):
    image: bytes
    decision: str
    outputs: Dict[str, Any]
    tools_run: List[str]
    tools_to_run: List[str]
    evaluated: bool


# -----------------------------------------------------------------
# 4.  Decision Node
# -----------------------------------------------------------------

def _initial_decision_prompt(image_bytes: bytes) -> str:
    """Build a metadata-rich decision prompt."""
    try:
        from PIL import Image as _PIL
        img = _PIL.open(BytesIO(image_bytes))
        w, h = img.size
        mode = img.mode
        size_kb = len(image_bytes) / 1024
        portrait = h > w * 1.2
        hint = (
            "Portrait orientation - likely a document/scan -> OCR recommended."
            if portrait else
            "Landscape/square - likely a photo or scene."
        )
    except Exception:
        w = h = mode = "?"
        size_kb = len(image_bytes) / 1024
        hint = "Unknown image structure."

    return f"""\
You are an intelligent vision agent deciding which analysis tools to apply to an image.

Image metadata:
- Dimensions : {w} x {h} pixels
- Color mode : {mode}
- File size  : {size_kb:.1f} KB
- Hint       : {hint}

Available tools:
  "ocr"      -> extract text (use when image contains text, is a document, form, scan, invoice, label)
  "describe" -> generate a natural language description (use for photos, scenes, artwork, diagrams)
  "detect"   -> list objects present (use when identifying items/people is useful)

Rules:
- You MUST select at least one tool
- You CAN select multiple tools (e.g. a document photo needs both ocr + describe)
- Base your decision purely on the metadata above

Return ONLY valid JSON - no explanation, no prose:
{{"tools": ["ocr", "describe", "detect"]}}"""


def decide_tools(state: State) -> State:
    print("[agent] NODE decide_tools -> querying LLM ...")
    prompt = _initial_decision_prompt(state["image"])
    raw = llm_call(prompt)
    print(f"[agent] LLM initial decision: {raw}")
    state["decision"] = raw
    
    try:
        import re as _re
        m = _re.search(r"\{.*?\}", raw, _re.DOTALL)
        if m:
            tools_to_run = json.loads(m.group()).get("tools", [])
        else:
            raise ValueError("no JSON found")
    except Exception as exc:
        print(f"[agent] JSON parse error: {exc} - fallback: all tools")
        tools_to_run = ["ocr", "describe", "detect"]
        
    state["tools_to_run"] = tools_to_run
    state["tools_run"] = []
    state["outputs"] = {}
    state["evaluated"] = False
    return state


# -----------------------------------------------------------------
# 5.  Tool Execution Node
# -----------------------------------------------------------------

def run_tools(state: State) -> State:
    tools_to_run = state.get("tools_to_run", [])
    print(f"[agent] NODE run_tools -> running: {tools_to_run}")

    img = state["image"]
    outputs: Dict[str, Any] = state.get("outputs", {})
    tools_run = state.get("tools_run", [])

    if "ocr" in tools_to_run and "ocr" not in tools_run:
        outputs["text"] = extract_text_from_image(img)
        tools_run.append("ocr")

    if "describe" in tools_to_run and "describe" not in tools_run:
        outputs["description"] = describe_image(img)
        tools_run.append("describe")

    if "detect" in tools_to_run and "detect" not in tools_run:
        outputs["objects"] = detect_objects(img)
        tools_run.append("detect")

    state["outputs"] = outputs
    state["tools_run"] = tools_run
    state["tools_to_run"] = []
    return state

def check_results(state: State) -> str:
    print("[agent] EDGE check_results -> evaluating if more tools are needed...")
    outputs = state.get("outputs", {})
    if "description" in outputs and not state.get("evaluated", False):
        return "re_decide"
    return END

def re_decide(state: State) -> State:
    print("[agent] NODE re_decide -> evaluating ALL outputs for missing and non-pertinent tools...")
    state["evaluated"] = True
    
    outputs = state.get("outputs", {})
    tools_run = state.get("tools_run", [])
    
    import json
    outputs_str = json.dumps(outputs, indent=2, ensure_ascii=False)
    if len(outputs_str) > 3000:
        outputs_str = outputs_str[:3000] + "\n...[TRUNCATED]"
    
    prompt = f"""You are a brilliant AI acting as a "Perfect Human Eye" supervising an image analysis pipeline.
Your job is to CROSS-ANALYZE all tool outputs and act as the ultimate judge to ensure the final result is perfectly coherent and highly pertinent.

IMPORTANT LANGUAGE NOTE: 
The "description" is often in French, while "objects" detected by YOLO are in English (e.g., 'car', 'truck', 'person'). You must mentally translate them to cross-reference logically!

Here are the tools already executed and their outputs:
{outputs_str}

Available extra tools to potentially run now:
- "ocr": extract text (CRITICAL to add if the outputs suggest it's a document, certificate, invoice, or has large visible readable text, but was not run)
- "detect": list objects (CRITICAL to add if it's a real-world scene with physical entities but was not run)

YOUR MISSIONS:
1. MISSING TOOLS: Based on the combined context, are we missing a critical tool? 
2. CROSS-VALIDATION & PRUNING: Compare all outputs against each other. 
   - If the "description" is generic, hallucinated, or completely unnecessary given the rest of the data, mark "description" for deletion.
   - If "objects" contain false positives (objects detected by YOLO that absolutely do not logically belong in the described scene), filter them out.
   - TRANSLATION: For the objects you decide to KEEP, TRANSLATE their names to French (e.g., 'truck (30%)' -> 'camion (30%)').
   - If "text" is just random garbage characters in a purely natural photo (like OCR noise), mark "text" for deletion.

Return ONLY JSON matching this exact schema:
{{
  "tools_to_run_next": ["list of missing tools to run, or empty list []"],
  "outputs_to_delete": ["keys from the outputs dictionary to completely remove (e.g. 'description', 'text', 'objects'), or empty list []"],
  "filtered_objects": ["list of logically verified AND translated-to-French objects. Return empty list [] if 'objects' is not present or all objects were false positives"]
}}
"""
    raw = llm_call(prompt)
    print(f"[agent] LLM re-decision & pruning: {raw}")
    
    try:
        import re as _re
        m = _re.search(r"\{.*?\}", raw, _re.DOTALL)
        if m:
            data = json.loads(m.group())
            missing_tools = data.get("tools_to_run_next", [])
            non_pertinent = data.get("outputs_to_delete", [])
            filtered_objects = data.get("filtered_objects", None)
        else:
            missing_tools = []
            non_pertinent = []
            filtered_objects = None
    except Exception:
        missing_tools = []
        non_pertinent = []
        filtered_objects = None
        
    missing_tools = [t for t in missing_tools if t not in tools_run and t in ["ocr", "detect", "describe"]]
    print(f"[agent] Missing tools identified: {missing_tools}")
    state["tools_to_run"] = missing_tools
    
    # Prune non-pertinent tools from outputs
    out_keys = {"text": "text", "ocr": "text", "objects": "objects", "detect": "objects", "description": "description", "describe": "description"}
    for t in non_pertinent:
        k = out_keys.get(t, t)
        if k in outputs:
            print(f"[agent] Pruning irrelevant output entirely: {k}")
            del outputs[k]
            
    # Apply LLM post-filtered objects logic
    if filtered_objects is not None and "objects" in outputs:
        # if the LLM filtered out everything, explicitly state it
        if not filtered_objects or len(filtered_objects) == 0:
             del outputs["objects"]
        else:
             outputs["objects"] = filtered_objects
             
    state["outputs"] = outputs
    return state


# -----------------------------------------------------------------
# 6.  Build Graph
# -----------------------------------------------------------------

_g = StateGraph(State)
_g.add_node("decide", decide_tools)
_g.add_node("run", run_tools)
_g.add_node("re_decide", re_decide)

_g.add_edge(START, "decide")
_g.add_edge("decide", "run")
_g.add_conditional_edges("run", check_results, {"re_decide": "re_decide", END: END})
_g.add_edge("re_decide", "run")

app = _g.compile()


# -----------------------------------------------------------------
# 7.  Public API
# -----------------------------------------------------------------

def analyze_image(image_bytes: bytes) -> Dict[str, Any]:
    """
    Run the full LangGraph pipeline on raw image bytes.
    Returns state dict: {image, decision, outputs, tools_run, tools_to_run, evaluated}.
    """
    print("[agent] Pipeline START")
    result = app.invoke({
        "image": image_bytes, 
        "decision": "", 
        "outputs": {}, 
        "tools_run": [], 
        "tools_to_run": [], 
        "evaluated": False
    })
    print("[agent] Pipeline DONE")
    return result
