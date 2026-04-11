import os
import base64
import requests
import streamlit as st
import subprocess
import sys
import time
import json

# Force UTF-8 output on Windows to avoid cp1252 UnicodeEncodeError
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ── LangGraph image agent (imported lazily to avoid startup delay) ──────────
try:
    from image_agent import analyze_image as _analyze_image
    AGENT_AVAILABLE = True
except Exception as _agent_import_err:
    AGENT_AVAILABLE = False
    _agent_import_err_msg = str(_agent_import_err)

BASE_HOST = "127.0.0.1"
BASE_PORT = 8800


st.set_page_config(
    page_title="Qualinova",
    layout="wide",
)

# ── Custom CSS ──────────────────────────────────────────────────────────────
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;600;700&display=swap');

html, body, [class*="css"] { font-family: 'Inter', sans-serif; }
</style>
""", unsafe_allow_html=True)

st.title("Qualinova")
st.markdown("Secure MongoDB document retrieval coupled with an intelligent LangGraph routing pipeline.")
st.divider()

if not AGENT_AVAILABLE:
    st.warning(f"LangGraph agent subsystem offline: `{_agent_import_err_msg}`. Ensure dependencies are installed.")

col1, col2 = st.columns([2, 1])

with col2:
    # Hidden config (app starts server automatically)
    host = BASE_HOST
    port = BASE_PORT
    mount = "/mcp"
    timeout_secs = 60
    base_url = f"http://{host}:{port}"
    if "base_url" not in st.session_state:
        st.session_state.base_url = base_url

    # Auto-start server silently on first load (once per streamlit session)
    if "server_started" not in st.session_state:
        st.session_state.server_started = False
    if not st.session_state.server_started:
        try:
            app_dir = os.path.dirname(os.path.abspath(__file__))
            cmd = [sys.executable, "-m", "uvicorn", "mongo_mcp_server:app", "--host", str(host), "--port", str(port), "--app-dir", app_dir]
            # start subprocess detached, silence output
            with open(os.devnull, "wb") as devnull:
                subprocess.Popen(cmd, cwd=app_dir, stdout=devnull, stderr=devnull)

            # wait briefly for server to start
            health_url = f"{base_url.rstrip('/')}{mount}/health"
            for _ in range(20):
                try:
                    r = requests.get(health_url, timeout=1)
                    if r.status_code == 200:
                        st.session_state.server_started = True
                        break
                except Exception:
                    time.sleep(0.2)
        except Exception:
            # do not show errors in UI (silent start)
            pass

    
    with st.expander("Configuration (advanced)", expanded=True):
        st.session_state["company_id"] = st.text_input("Company ID", value=st.session_state.get("company_id", "DEFAULT_COMPANY"))
        st.session_state.data_source = st.radio("Select Data Source", ["MongoDB", "Google Drive"])
        
        if st.session_state.data_source == "MongoDB":
            uri_in = st.text_input("Mongo URI", value=os.environ.get("MONGO_URI", ""))
            db_in = st.text_input("DB name", value=os.environ.get("MONGO_DB", ""))
            col_in = st.text_input("Collection name", value=os.environ.get("MONGO_COLLECTION", ""))
            if st.button("Apply config", key="mongo_btn"):
                try:
                    cfg_url = f"{base_url.rstrip('/')}{mount}/config"
                    payload = {k: v for k, v in {"MONGO_URI": uri_in, "DB_NAME": db_in, "COLLECTION_NAME": col_in}.items() if v}
                    if not payload:
                        st.error("Specify at least one value to update.")
                    else:
                        r = requests.post(cfg_url, json=payload, timeout=60)
                        if r.status_code == 200:
                            st.success("Mongo config updated")
                        else:
                            st.error(f"Config update failed: {r.status_code} - {r.text}")
                except Exception as e:
                    st.error(f"Config update error: {e}")
        else:
            gdrive_link = st.text_input("Public Google Drive Folder Link", value=st.session_state.get("gdrive_folder_link", ""))
            api_key = st.text_input("Google API Key", value=os.environ.get("GOOGLE_API_KEY", ""), type="password")
            if st.button("Apply config", key="gdrive_btn"):
                st.session_state["gdrive_folder_link"] = gdrive_link
                try:
                    cfg_url = f"{base_url.rstrip('/')}{mount}/config"
                    if api_key:
                        r = requests.post(cfg_url, json={"GOOGLE_API_KEY": api_key}, timeout=60)
                        if r.status_code == 200:
                            st.success("Google Drive API config updated")
                        else:
                            st.error(f"Config update failed: {r.status_code} - {r.text}")
                    elif gdrive_link:
                        st.success("Folder link cached.")
                except Exception as e:
                    st.error(f"Config update error: {e}")
    # server target display intentionally hidden

with col1:
    
    data_source = st.session_state.get("data_source", "MongoDB")
    st.subheader(f"Documents in {data_source}")
    # Call MCP server /call to list documents
    base = st.session_state.get("base_url", f"http://{BASE_HOST}:{BASE_PORT}")
    mount = st.session_state.get("mount", "/mcp")
    docs = []
    
    try:
        r = None
        if data_source == "MongoDB":
            r = requests.post(
                f"{base.rstrip('/')}{mount}/call",
                json={"tool": "list_mongo_documents", "args": [], "kwargs": {"limit": 200}},
                timeout=timeout_secs,
            )
        else:
            gdrive_folder_link = st.session_state.get("gdrive_folder_link", "")
            if not gdrive_folder_link:
                st.info("Please configure the Google Drive Folder Link")
            else:
                r = requests.post(
                    f"{base.rstrip('/')}{mount}/call",
                    json={"tool": "list_gdrive_folder_public", "args": [gdrive_folder_link]},
                    timeout=timeout_secs,
                )
                
        if r is not None:
            if r.status_code != 200:
                st.error(f"Error listing documents: {r.status_code} {r.text}")
                docs = []
            else:
                try:
                    docs = r.json()
                except Exception:
                    st.error(f"Invalid JSON response: {r.text}")
                    docs = []
    except Exception as e:
        st.error(f"Error contacting server: {e}")
        docs = []

    if docs and isinstance(docs, list) and len(docs) > 0 and "error" in docs[0]:
        st.error(docs[0]["error"])
    else:
        if data_source == "MongoDB":
            filenames = [d.get("filename") for d in docs if d.get("filename")]
        else:
            filenames = [d.get("name") for d in docs if d.get("name")]
            
        st.write(f"Found {len(filenames)} documents")
        choice = st.selectbox("Select document", options=[""] + filenames)

        if choice:
            if data_source == "MongoDB":
                meta = next((d for d in docs if d.get("filename") == choice), {})
                ftype = (meta.get("filetype") or "").lower()
            else:
                meta = next((d for d in docs if d.get("name") == choice), {})
                ftype = (meta.get("type") or "").lower()
                file_link = meta.get("link", "")

            is_image = any(
                ftype.endswith(ext)
                for ext in ("png", "jpg", "jpeg", "gif", "bmp", "webp", "tiff")
            ) or any(
                choice.lower().endswith(ext)
                for ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tiff")
            )

            if not is_image:
                if "pdf" in ftype:
                    if data_source == "MongoDB":
                        r = requests.post(f"{base.rstrip('/')}{mount}/call", json={"tool": "read_mongo_pdf", "args": [choice], "kwargs": {"max_pages": 5}}, timeout=60)
                    else:
                        r = requests.post(f"{base.rstrip('/')}{mount}/call", json={"tool": "read_gdrive_pdf_public", "args": [file_link], "kwargs": {"max_pages": 5}}, timeout=60)
                    
                    if r.status_code == 200:
                        content = r.json()
                        st.subheader("PDF Text Preview")
                        st.text_area("", value=content if isinstance(content, str) else str(content), height=400)
                        
                        # Save to Redis
                        try:
                            redis_url = "https://clean-hare-92021.upstash.io"
                            redis_token = "gQAAAAAAAWd1AAIncDIzZWU4ZjlkOWJhYmI0MTdmYjQwZDQ4NmM3ZmI4ZWI2ZHAyOTIwMjE"
                            
                            payload = {
                                "company_id": st.session_state.get("company_id", "DEFAULT_COMPANY"),
                                "filename": choice,
                                "filetype": ftype,
                                "analysis": {"PDF Text Preview": content},
                            }
                            
                            import json
                            headers = {"Authorization": f"Bearer {redis_token}"}
                            redis_res = requests.post(
                                f"{redis_url}/set/analysis:{choice}", 
                                data=json.dumps(payload),
                                headers=headers,
                                timeout=10
                            )
                            if redis_res.status_code == 200:
                                st.success(f"Success ✅: Analysis for `{choice}` saved to Upstash Redis!")
                            else:
                                st.warning(f"Failed to save to Redis: {redis_res.text}")
                        except Exception as e:
                            st.error(f"Redis integration error: {e}")
                    else:
                        st.error(r.text)
                else:
                    if data_source == "MongoDB":
                        r = requests.post(f"{base.rstrip('/')}{mount}/call", json={"tool": "read_mongo_text", "args": [choice]}, timeout=60)
                    else:
                        r = requests.post(f"{base.rstrip('/')}{mount}/call", json={"tool": "read_gdrive_text_public", "args": [file_link]}, timeout=60)
                        
                    if r.status_code == 200:
                        text = r.json()
                        st.subheader("Text Preview")
                        st.text_area("", value=text if isinstance(text, str) else str(text), height=400)
                        
                        # Save to Redis
                        try:
                            redis_url = "https://clean-hare-92021.upstash.io"
                            redis_token = "gQAAAAAAAWd1AAIncDIzZWU4ZjlkOWJhYmI0MTdmYjQwZDQ4NmM3ZmI4ZWI2ZHAyOTIwMjE"
                            
                            payload = {
                                "company_id": st.session_state.get("company_id", "DEFAULT_COMPANY"),
                                "filename": choice,
                                "filetype": ftype,
                                "analysis": {"Text Preview": text},
                            }
                            
                            import json
                            headers = {"Authorization": f"Bearer {redis_token}"}
                            redis_res = requests.post(
                                f"{redis_url}/set/analysis:{choice}", 
                                data=json.dumps(payload),
                                headers=headers,
                                timeout=10
                            )
                            if redis_res.status_code == 200:
                                st.success(f"Success ✅: Analysis for `{choice}` saved to Upstash Redis!")
                            else:
                                st.warning(f"Failed to save to Redis: {redis_res.text}")
                        except Exception as e:
                            st.error(f"Redis integration error: {e}")
                    else:
                        st.error(r.text)

            # ── Raw bytes via get_*_document_bytes ────────────────────
            if data_source == "MongoDB":
                r2 = requests.post(
                    f"{base.rstrip('/')}{mount}/call",
                    json={"tool": "get_mongo_document_bytes", "args": [choice]},
                    timeout=60,
                )
            else:
                r2 = requests.post(
                    f"{base.rstrip('/')}{mount}/call",
                    json={"tool": "get_gdrive_document_bytes_public", "args": [file_link]},
                    timeout=60,
                )
                
            if r2.status_code == 200:
                raw = r2.json()
                if raw.get("error"):
                    st.warning(f"Raw retrieval error: {raw.get('error')}")
                else:
                    content_field = raw.get("content")
                    if raw.get("_content_base64") or (is_image and isinstance(content_field, str)):
                        try:
                            data = base64.b64decode(content_field)
                        except Exception:
                            data = content_field.encode("utf-8")
                    else:
                        if isinstance(content_field, str):
                            data = content_field.encode("utf-8")
                        elif isinstance(content_field, (bytes, bytearray)):
                            data = bytes(content_field)
                        else:
                            data = str(content_field).encode("utf-8")

                    if is_image:
                        # ── Aperçu image ──────────────────────────────────────
                        st.image(data, caption=choice, use_container_width=True)

                        # ── Analyse IA automatique ────────────────────────────
                        st.markdown("---")
                        st.markdown("### AI Analysis Pipeline")

                        if not AGENT_AVAILABLE:
                            st.error(f"Agent Unavailable: `{_agent_import_err_msg}`")
                        else:
                            result_key = f"agent_result_{choice}"

                            # Lance l'analyse automatiquement à la 1ère sélection
                            if result_key not in st.session_state:
                                with st.spinner("Processing image via intelligent pipeline..."):
                                    try:
                                        st.session_state[result_key] = _analyze_image(data)
                                    except Exception as _err:
                                        st.session_state[result_key] = {"error": str(_err)}

                            result = st.session_state.get(result_key, {})

                            # Relancer manuellement si besoin
                            if st.button("Rerun Analysis", key=f"rerun_{choice}"):
                                with st.spinner("Reprocessing image..."):
                                    try:
                                        st.session_state[result_key] = _analyze_image(data)
                                        st.rerun()
                                    except Exception as _err:
                                        st.error(f"Error: {_err}")

                            if "error" in result:
                                st.error(f"Error: {result['error']}")
                            else:
                                outputs = result.get("outputs", {})

                                # ── Décision de l'agent ───────────────────────
                                decision_raw = result.get("decision", "")
                                import re as _re
                                try:
                                    _m = _re.search(r"\{.*?\}", decision_raw, _re.DOTALL)
                                    tools_used = json.loads(_m.group()).get("tools", []) if _m else []
                                except Exception:
                                    tools_used = list(outputs.keys())

                                # Provide friendly names
                                friendly_names = {
                                    "ocr": "OCR Engine",
                                    "describe": "Context Analysis",
                                    "detect": "YOLOv8 Detection"
                                }
                                formatted_tools = [friendly_names.get(t, t) for t in tools_used]
                                tools_str = " • ".join(formatted_tools) if formatted_tools else "None"

                                st.info(f"**Pipeline Routing Diagnostics**\n\nThe intelligence layer has evaluated the file structure and routed execution to the following subsystems:\n\n**{tools_str}**")

                                # ── Description ───────────────────────────────
                                if "description" in outputs:
                                    with st.expander("Visual Analysis", expanded=True):
                                        st.markdown("#### Contextual Description")
                                        st.write(outputs['description'])

                                # ── OCR ───────────────────────────────────────
                                if "text" in outputs:
                                    with st.expander("Extracted Text Content", expanded=True):
                                        st.markdown("#### Document Content")
                                        st.code(outputs['text'], language=None)

                                # ── Objets ────────────────────────────────────
                                if "objects" in outputs:
                                    with st.expander("Object Detection Details", expanded=True):
                                        st.markdown("#### Physical Entities")
                                        st.write(", ".join(outputs["objects"]))

                                # ── JSON brut ─────────────────────────────────
                                with st.expander("System State Trace (JSON)", expanded=False):
                                    st.json({k: v for k, v in result.items() if k != "image"})

                                # ── Save to Redis ───────────────────────────────
                                try:
                                    redis_url = "https://clean-hare-92021.upstash.io"
                                    redis_token = "gQAAAAAAAWd1AAIncDIzZWU4ZjlkOWJhYmI0MTdmYjQwZDQ4NmM3ZmI4ZWI2ZHAyOTIwMjE"
                                    
                                    payload = {
                                        "company_id": st.session_state.get("company_id", "DEFAULT_COMPANY"),
                                        "filename": choice,
                                        "filetype": ftype,
                                        "analysis": outputs,
                                    }
                                    
                                    import json
                                    headers = {"Authorization": f"Bearer {redis_token}"}
                                    # Store using a set command: key is 'analysis:<filename>', value is JSON string
                                    redis_res = requests.post(
                                        f"{redis_url}/set/analysis:{choice}", 
                                        data=json.dumps(payload),
                                        headers=headers,
                                        timeout=10
                                    )
                                    if redis_res.status_code == 200:
                                        st.success(f"Success ✅: Analysis for `{choice}` saved to Upstash Redis!")
                                    else:
                                        st.warning(f"Failed to save to Redis: {redis_res.text}")
                                except Exception as e:
                                    st.error(f"Redis integration error: {e}")
            else:
                st.warning(f"Raw retrieval failed: {r2.text}")
