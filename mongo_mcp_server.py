import requests
import io
import os
from pathlib import Path
from typing import List, Dict, Any

import fitz
from mcp.server.fastmcp import FastMCP
from fastapi import FastAPI
from pymongo import MongoClient
from fastapi import Request
from fastapi.responses import JSONResponse
import base64




# Configuration (can be overridden by env vars)
MONGO_URI = os.environ.get("MONGO_URI")
DB_NAME = os.environ.get("MONGO_DB")
COLLECTION_NAME = os.environ.get("MONGO_COLLECTION")

# Runtime server-side config (can be updated via HTTP by the client)
SERVER_CONFIG = {
    "MONGO_URI": MONGO_URI,
    "DB_NAME": DB_NAME,
    "COLLECTION_NAME": COLLECTION_NAME,
    "GOOGLE_API_KEY": os.environ.get("GOOGLE_API_KEY", "AIzaSyC1w7qNkqZH4DPpFMZQj8oKdt80AYw_GEM"),
}


mcp = FastMCP("mongo-mcp")

# We'll expose a plain FastAPI `app` for HTTP calls (don't rely on FastMCP internals).
app = FastAPI()
MOUNT = os.environ.get("MCP_MOUNT", "/mcp")


def _connect(uri: str = None, db_name: str = None, collection_name: str = None):
    """Connect to MongoDB using provided overrides or server runtime config."""
    # Use explicit args if provided, otherwise fall back to SERVER_CONFIG
    uri = uri or SERVER_CONFIG.get("MONGO_URI")
    db_name = db_name or SERVER_CONFIG.get("DB_NAME")
    collection_name = collection_name or SERVER_CONFIG.get("COLLECTION_NAME")
    # Validate config – require runtime values (no silent defaults)
    if not uri:
        raise ValueError("MONGO_URI is not configured on the server. Set it via POST {mount}/config or environment variable.")
    if not db_name:
        raise ValueError("DB_NAME is not configured on the server. Set it via POST {mount}/config or environment variable.")
    if not collection_name:
        raise ValueError("COLLECTION_NAME is not configured on the server. Set it via POST {mount}/config or environment variable.")
    client = MongoClient(uri)
    db = client[db_name]
    col = db[collection_name]
    return client, db, col


def extract_pdf_text_bytes(content: bytes, max_pages: int = 10) -> str:
    try:
        doc = fitz.open(stream=io.BytesIO(content), filetype="pdf")
    except Exception:
        return ""
    pages = []
    for i, page in enumerate(doc):
        if i >= max_pages:
            break
        pages.append(f"--- Page {i+1} ---\n" + page.get_text())
    return "\n\n".join(pages)


@mcp.tool()
def list_mongo_documents(limit: int = 100) -> List[Dict[str, Any]]:
    """List documents stored in MongoDB collection.

    Returns a list of dicts: {"filename","filetype","size","_id"}
    """
    try:
        _, _, col = _connect()
        cursor = col.find({}, projection={"filename": 1, "filetype": 1, "content": 1}).limit(limit)
        out = []
        for d in cursor:
            size = None
            content = d.get("content")
            if isinstance(content, (bytes, bytearray)):
                size = len(content)
            out.append({
                "filename": d.get("filename"),
                "filetype": d.get("filetype"),
                "size": size,
                "_id": str(d.get("_id")),
            })
        return out
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def read_mongo_text(filename: str) -> str:
    """Return text content for a document stored in MongoDB.

    If the `content` field is bytes, attempt UTF-8 decode.
    """
    try:
        _, _, col = _connect()
        doc = col.find_one({"filename": filename})
        if not doc:
            return f"File not found: {filename}"
        content = doc.get("content")
        if content is None:
            return f"No content for file: {filename}"
        if isinstance(content, (bytes, bytearray)):
            try:
                return content.decode("utf-8")
            except Exception:
                return f"Binary content (non-UTF8) for {filename}"
        return str(content)
    except Exception as e:
        return f"Error: {e}"


@mcp.tool()
def read_mongo_pdf(filename: str, max_pages: int = 10) -> str:
    """Extract text from a PDF stored in MongoDB under `content` bytes."""
    try:
        _, _, col = _connect()
        doc = col.find_one({"filename": filename})
        if not doc:
            return f"File not found: {filename}"
        content = doc.get("content")
        if not isinstance(content, (bytes, bytearray)):
            return f"Content for {filename} is not binary PDF"
        return extract_pdf_text_bytes(bytes(content), max_pages=max_pages)
    except Exception as e:
        return f"Error: {e}"


@mcp.tool()
def get_mongo_document_bytes(filename: str) -> Dict[str, Any]:
    """Return raw document metadata and bytes (base64 not applied).

    Useful when the client wants the raw bytes.
    """
    try:
        _, _, col = _connect()
        doc = col.find_one({"filename": filename})
        if not doc:
            return {"error": "not found"}
        content = doc.get("content")
        return {"filename": doc.get("filename"), "filetype": doc.get("filetype"), "content": content}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def search_mongo_documents(query: str, max_results: int = 50) -> List[Dict[str, Any]]:
    """Simple text search across text fields and PDFs (first N results).

    Scans documents and extracts snippets where the query appears.
    """
    try:
        _, _, col = _connect()
        results = []
        cursor = col.find({}, projection={"filename": 1, "filetype": 1, "content": 1}).limit(1000)
        for d in cursor:
            if len(results) >= max_results:
                break
            fname = d.get("filename")
            ftype = (d.get("filetype") or "").lower()
            content = d.get("content")
            try:
                text = ""
                if isinstance(content, (bytes, bytearray)) and ftype == "pdf":
                    text = extract_pdf_text_bytes(bytes(content), max_pages=5)
                elif isinstance(content, (bytes, bytearray)):
                    try:
                        text = content.decode("utf-8")
                    except Exception:
                        text = ""
                else:
                    text = str(content)

                if query.lower() in text.lower():
                    idx = text.lower().index(query.lower())
                    snippet = text[max(0, idx - 100): idx + 200]
                    results.append({"file": fname, "snippet": snippet})
            except Exception as e:
                results.append({"file": fname, "error": str(e)})
        return results if results else [{"message": "No results found"}]
    except Exception as e:
        return [{"error": str(e)}]


# Map of tool names to callables (local functions)

DOCS_DIR = Path(__file__).parent / "documents"
DOCS_DIR.mkdir(exist_ok=True)

GOOGLE_API_KEY = "AIzaSyC1w7qNkqZH4DPpFMZQj8oKdt80AYw_GEM"  # for public Google Drive folders





def download_file(url: str) -> bytes:
    response = requests.get(url, allow_redirects=True, timeout=30)
    response.raise_for_status()
    return response.content

def extract_pdf_text(content: bytes, max_pages: int = 10) -> str:
    doc = fitz.open(stream=io.BytesIO(content), filetype="pdf")
    pages = []
    for i, page in enumerate(doc):
        if i >= max_pages:
            break
        pages.append(f"--- Page {i+1} ---\n{page.get_text()}")
    return "\n\n".join(pages)

def get_gdrive_file_id(link: str) -> str:
    if "/d/" in link:
        return link.split("/d/")[1].split("/")[0]
    elif "id=" in link:
        return link.split("id=")[1].split("&")[0]
    raise ValueError(f"Cannot extract file ID from: {link}")

def get_gdrive_folder_id(link: str) -> str:
    if "/folders/" in link:
        return link.split("/folders/")[1].split("?")[0].split("/")[0]
    elif "id=" in link:
        return link.split("id=")[1].split("&")[0]
    raise ValueError(f"Cannot extract folder ID from: {link}")

def get_gdrive_download_url(link: str) -> str:
    file_id = get_gdrive_file_id(link)
    return f"https://drive.google.com/uc?export=download&id={file_id}"

def get_onedrive_share_token(share_url: str) -> str:
    encoded = base64.b64encode(share_url.encode()).decode()
    encoded = encoded.rstrip("=").replace("/", "_").replace("+", "-")
    return f"u!{encoded}"

def graph_request(path: str, token: str = None) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = requests.get(path, headers=headers, timeout=30)
    response.raise_for_status()
    return response.json()


# ════════════════════════════════════════════════════════════════
# LOCAL TOOLS
# ════════════════════════════════════════════════════════════════

@mcp.tool()
def list_documents() -> list[str]:
    """List all local documents and PDFs in the documents folder."""
    return [
        str(f.relative_to(DOCS_DIR))
        for f in DOCS_DIR.rglob("*")
        if f.suffix in {".pdf", ".txt", ".md", ".docx"}
    ]

# @mcp.tool()
# def read_local_file(filename: str) -> str:
#     """Read a local plain text or markdown file by filename."""
#     path = DOCS_DIR / filename
#     if not path.exists():
#         return f"File not found: {filename}. Available: {list_documents()}"
#     return path.read_text(encoding="utf-8")

@mcp.tool()
def read_local_file(filename: str) -> str:
    """Read a local text, markdown, or Word document."""
    path = DOCS_DIR / filename
    if not path.exists():
        return f"File not found: {filename}. Available: {list_documents()}"

    if path.suffix in {".txt", ".md"}:
        return path.read_text(encoding="utf-8")

    elif path.suffix == ".docx":
        from docx import Document
        doc = Document(str(path))
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())

    else:
        return f"Unsupported file type: {path.suffix}. Supported: .txt, .md, .docx"

@mcp.tool()
def read_local_pdf(filename: str, max_pages: int = 10) -> str:
    """Extract text from a local PDF file by filename."""
    path = DOCS_DIR / filename
    if not path.exists():
        return f"File not found: {filename}. Available: {list_documents()}"
    return extract_pdf_text(path.read_bytes(), max_pages)

@mcp.tool()
def search_local_documents(query: str) -> list[dict]:
    """Search for a keyword across all local documents and PDFs."""
    results = []
    for f in DOCS_DIR.rglob("*"):
        try:
            if f.suffix == ".pdf":
                doc = fitz.open(str(f))
                for i, page in enumerate(doc):
                    text = page.get_text()
                    if query.lower() in text.lower():
                        idx = text.lower().index(query.lower())
                        results.append({
                            "file": f.name,
                            "page": i + 1,
                            "snippet": text[max(0, idx - 100):idx + 200],
                        })
            elif f.suffix in {".txt", ".md"}:
                text = f.read_text(encoding="utf-8")
                if query.lower() in text.lower():
                    idx = text.lower().index(query.lower())
                    results.append({
                        "file": f.name,
                        "snippet": text[max(0, idx - 100):idx + 200],
                    })
        except Exception as e:
            results.append({"file": f.name, "error": str(e)})
    return results if results else [{"message": "No results found"}]


# ════════════════════════════════════════════════════════════════
# GOOGLE DRIVE — PUBLIC
# ════════════════════════════════════════════════════════════════

@mcp.tool()
def list_gdrive_folder_public(folder_link: str) -> list[dict]:
    """List all files in a public Google Drive folder. Requires GOOGLE_API_KEY."""
    try:
        from googleapiclient.discovery import build
        
        api_key = SERVER_CONFIG.get("GOOGLE_API_KEY") or GOOGLE_API_KEY
        folder_id = get_gdrive_folder_id(folder_link)
        service = build("drive", "v3", developerKey=api_key)
        results = []
        page_token = None
        while True:
            response = service.files().list(
                q=f"'{folder_id}' in parents and trashed=false",
                fields="nextPageToken, files(id, name, mimeType, size, modifiedTime)",
                pageToken=page_token,
            ).execute()
            for f in response.get("files", []):
                results.append({
                    "name": f["name"],
                    "id": f["id"],
                    "type": f["mimeType"].split(".")[-1],
                    "size_kb": round(int(f.get("size", 0)) / 1024, 1),
                    "modified": f.get("modifiedTime", ""),
                    "link": f"https://drive.google.com/file/d/{f['id']}/view",
                })
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return results
    except Exception as e:
        return [{"error": str(e)}]

@mcp.tool()
def read_gdrive_pdf_public(link: str, max_pages: int = 10) -> str:
    """Extract text from a public Google Drive PDF share link."""
    try:
        content = download_file(get_gdrive_download_url(link))
        return extract_pdf_text(content, max_pages)
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def read_gdrive_text_public(link: str) -> str:
    """Read a public Google Drive text or markdown file share link."""
    try:
        return download_file(get_gdrive_download_url(link)).decode("utf-8")
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def search_gdrive_pdf_public(link: str, query: str, max_pages: int = 20) -> list[dict]:
    """Search for a keyword inside a public Google Drive PDF."""
    try:
        content = download_file(get_gdrive_download_url(link))
        doc = fitz.open(stream=io.BytesIO(content), filetype="pdf")
        results = []
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            text = page.get_text()
            if query.lower() in text.lower():
                idx = text.lower().index(query.lower())
                results.append({
                    "page": i + 1,
                    "snippet": text[max(0, idx - 100):idx + 200],
                })
        return results
    except Exception as e:
        return [{"error": str(e)}]

@mcp.tool()
def read_gdrive_folder_pdf_public(folder_link: str, filename: str, max_pages: int = 10) -> str:
    """Read a specific PDF by filename from a public Google Drive folder."""
    try:
        files = list_gdrive_folder_public(folder_link)
        if files and "error" in files[0]:
            return files[0]["error"]
        match = next((f for f in files if f["name"] == filename), None)
        if not match:
            return f"File '{filename}' not found. Available: {[f['name'] for f in files]}"
        return read_gdrive_pdf_public(match["link"], max_pages)
    except Exception as e:
        return f"Error: {e}"


# ════════════════════════════════════════════════════════════════
# GOOGLE DRIVE — PRIVATE (OAuth2)
# ════════════════════════════════════════════════════════════════

def get_gdrive_service_private():
    """Get authenticated Google Drive service using OAuth2."""
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
    creds = None
    token_path = Path(__file__).parent / "google_token.json"
    creds_path = Path(__file__).parent / "credentials.json"

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            from google.auth.transport.requests import Request
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
            creds = flow.run_local_server(port=0)
        with open(token_path, "w") as f:
            f.write(creds.to_json())
    return build("drive", "v3", credentials=creds)

@mcp.tool()
def list_gdrive_folder_private(folder_id: str) -> list[dict]:
    """List all files in a private Google Drive folder using its folder ID."""
    try:
        service = get_gdrive_service_private()
        results = []
        page_token = None
        while True:
            response = service.files().list(
                q=f"'{folder_id}' in parents and trashed=false",
                fields="nextPageToken, files(id, name, mimeType, size, modifiedTime)",
                pageToken=page_token,
            ).execute()
            for f in response.get("files", []):
                results.append({
                    "name": f["name"],
                    "id": f["id"],
                    "type": f["mimeType"].split(".")[-1],
                    "size_kb": round(int(f.get("size", 0)) / 1024, 1),
                    "modified": f.get("modifiedTime", ""),
                })
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return results
    except Exception as e:
        return [{"error": str(e)}]

@mcp.tool()
def read_gdrive_pdf_private(file_id: str, max_pages: int = 10) -> str:
    """Read a private Google Drive PDF by file ID."""
    try:
        from googleapiclient.http import MediaIoBaseDownload
        service = get_gdrive_service_private()
        request = service.files().get_media(fileId=file_id)
        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return extract_pdf_text(buffer.getvalue(), max_pages)
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def read_gdrive_text_private(file_id: str) -> str:
    """Read a private Google Drive text file by file ID."""
    try:
        from googleapiclient.http import MediaIoBaseDownload
        service = get_gdrive_service_private()
        request = service.files().get_media(fileId=file_id)
        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buffer.getvalue().decode("utf-8")
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def search_gdrive_folder_private(folder_id: str, query: str) -> list[dict]:
    """Search for a keyword across all PDFs in a private Google Drive folder."""
    try:
        files = list_gdrive_folder_private(folder_id)
        if files and "error" in files[0]:
            return files
        results = []
        for f in files:
            if "pdf" in f["type"].lower():
                text = read_gdrive_pdf_private(f["id"], max_pages=50)
                if query.lower() in text.lower():
                    idx = text.lower().index(query.lower())
                    results.append({
                        "file": f["name"],
                        "snippet": text[max(0, idx - 100):idx + 200],
                    })
        return results
    except Exception as e:
        return [{"error": str(e)}]


# ════════════════════════════════════════════════════════════════
# ONEDRIVE — PUBLIC
# ════════════════════════════════════════════════════════════════

# @mcp.tool()
# def list_onedrive_folder_public(link: str) -> list[dict]:
#     """List all files in a public OneDrive shared folder link."""
#     try:
#         token = get_onedrive_share_token(link)
#         base = f"https://graph.microsoft.com/v1.0/shares/{token}"

#         meta = requests.get(
#             f"{base}/driveItem",
#             headers={"Accept": "application/json"},
#             timeout=30,
#         )
#         if meta.status_code == 401:
#             return [{"error": "Folder is private — use private OneDrive tools with OAuth."}]
#         meta.raise_for_status()
#         item = meta.json()

#         drive_id = item["parentReference"]["driveId"]
#         item_id = item["id"]

#         children = requests.get(
#             f"https://graph.microsoft.com/v1.0/drives/{drive_id}/items/{item_id}/children",
#             headers={"Accept": "application/json"},
#             timeout=30,
#         )
#         children.raise_for_status()

#         results = []
#         for f in children.json().get("value", []):
#             results.append({
#                 "name": f["name"],
#                 "id": f["id"],
#                 "size_kb": round(f.get("size", 0) / 1024, 1),
#                 "is_folder": "folder" in f,
#                 "modified": f.get("lastModifiedDateTime", ""),
#                 "download_url": f.get("@microsoft.graph.downloadUrl", ""),
#             })
#         return results
#     except requests.HTTPError as e:
#         if e.response.status_code == 401:
#             return [{"error": "Folder is private — use private OneDrive tools with OAuth."}]
#         return [{"error": f"HTTP {e.response.status_code}: {e.response.text[:200]}"}]
#     except Exception as e:
#         return [{"error": str(e)}]
@mcp.tool()
def list_onedrive_folder_public(link: str) -> list[dict]:
    """List all files in a OneDrive shared folder link."""
    try:
        token = get_onedrive_share_token(link)
        base = f"https://graph.microsoft.com/v1.0/shares/{token}"

        # First try without auth (truly public links)
        meta = requests.get(
            f"{base}/driveItem",
            headers={"Accept": "application/json"},
            timeout=30,
        )

        # If 401, retry WITH auth token (personal share links need it)
        if meta.status_code == 401:
            try:
                auth_token = get_onedrive_token_private()
                meta = requests.get(
                    f"{base}/driveItem",
                    headers={
                        "Accept": "application/json",
                        "Authorization": f"Bearer {auth_token}",
                    },
                    timeout=30,
                )
            except Exception:
                return [{"error": "Folder is private — use private OneDrive tools with OAuth."}]

        meta.raise_for_status()
        item = meta.json()

        drive_id = item["parentReference"]["driveId"]
        item_id = item["id"]

        # Get auth token for children request
        try:
            auth_token = get_onedrive_token_private()
            auth_header = {"Authorization": f"Bearer {auth_token}"}
        except Exception:
            auth_header = {}

        results = []
        next_link = f"https://graph.microsoft.com/v1.0/drives/{drive_id}/items/{item_id}/children"
        
        while next_link:
            children = requests.get(
                next_link,
                headers={"Accept": "application/json", **auth_header},
                timeout=30,
            )
            children.raise_for_status()
            data = children.json()
            
            for f in data.get("value", []):
                results.append({
                    "name": f["name"],
                    "id": f["id"],
                    "size_kb": round(f.get("size", 0) / 1024, 1),
                    "is_folder": "folder" in f,
                    "modified": f.get("lastModifiedDateTime", ""),
                    "download_url": f.get("@microsoft.graph.downloadUrl", ""),
                })
            
            next_link = data.get("@odata.nextLink")
        
        return results if results else [{"message": "Folder is empty"}]

    except requests.HTTPError as e:
        return [{"error": f"HTTP {e.response.status_code}: {e.response.text[:200]}"}]
    except Exception as e:
        return [{"error": str(e)}]

@mcp.tool()
def read_onedrive_pdf_public(link: str, max_pages: int = 10) -> str:
    """Extract text from a public OneDrive PDF share link."""
    try:
        token = get_onedrive_share_token(link)
        data = graph_request(f"https://graph.microsoft.com/v1.0/shares/{token}/driveItem")
        download_url = data.get("@microsoft.graph.downloadUrl")
        if not download_url:
            return "Could not get download URL — file may be private."
        return extract_pdf_text(download_file(download_url), max_pages)
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def read_onedrive_text_public(link: str) -> str:
    """Read a public OneDrive text file share link."""
    try:
        token = get_onedrive_share_token(link)
        data = graph_request(f"https://graph.microsoft.com/v1.0/shares/{token}/driveItem")
        download_url = data.get("@microsoft.graph.downloadUrl")
        if not download_url:
            return "Could not get download URL — file may be private."
        return download_file(download_url).decode("utf-8")
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def read_onedrive_folder_pdf_public(folder_link: str, filename: str, max_pages: int = 10) -> str:
    """Read a specific PDF by filename from a public OneDrive shared folder."""
    try:
        files = list_onedrive_folder_public(folder_link)
        if files and "error" in files[0]:
            return files[0]["error"]
        match = next((f for f in files if f["name"] == filename), None)
        if not match:
            return f"File '{filename}' not found. Available: {[f['name'] for f in files]}"
        if not match.get("download_url"):
            return f"No download URL for {filename} — may be private."
        return extract_pdf_text(download_file(match["download_url"]), max_pages)
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def search_onedrive_folder_public(folder_link: str, query: str) -> list[dict]:
    """Search for a keyword across all PDFs in a public OneDrive folder."""
    try:
        files = list_onedrive_folder_public(folder_link)
        if files and "error" in files[0]:
            return files
        results = []
        for f in files:
            if f["name"].endswith(".pdf") and f.get("download_url"):
                content = download_file(f["download_url"])
                doc = fitz.open(stream=io.BytesIO(content), filetype="pdf")
                for i, page in enumerate(doc):
                    text = page.get_text()
                    if query.lower() in text.lower():
                        idx = text.lower().index(query.lower())
                        results.append({
                            "file": f["name"],
                            "page": i + 1,
                            "snippet": text[max(0, idx - 100):idx + 200],
                        })
        return results
    except Exception as e:
        return [{"error": str(e)}]


# ════════════════════════════════════════════════════════════════
# ONEDRIVE — PRIVATE (OAuth2 via MSAL)
# ════════════════════════════════════════════════════════════════

ONEDRIVE_CLIENT_ID = "ee8ba4d3-1956-42f2-becf-7b49aa021deb"
GRAPH_URL = "https://graph.microsoft.com/v1.0"
def get_onedrive_token_private() -> str:
    import msal, json

    SCOPES = ["https://graph.microsoft.com/.default"]
    token_path = Path(__file__).parent / "onedrive_token.json"

    app = msal.PublicClientApplication(
        ONEDRIVE_CLIENT_ID,
        authority="https://login.microsoftonline.com/consumers",
    )

    # Try silent refresh first
    accounts = app.get_accounts()
    if accounts:
        result = app.acquire_token_silent(SCOPES, account=accounts[0])
        if result and "access_token" in result:
            return result["access_token"]

    # Load from saved token file
    if token_path.exists():
        with open(token_path) as f:
            cached = json.load(f)
        if "access_token" in cached:
            return cached["access_token"]

    raise Exception(
        "OneDrive token expired or missing. "
        "Run 'python auth_onedrive.py' to re-authenticate."
    )
# ```

# If that still fails, the issue is your Azure app registration type. Check this in Azure Portal:

# 1. Go to **App registrations** → your app
# 2. Click **Authentication** in the left menu
# 3. Under **Supported account types** make sure it's set to:
# ```
#    Accounts in any organizational directory and personal Microsoft accounts

def graph_private(path: str) -> dict:
    token = get_onedrive_token_private()
    response = requests.get(
        f"{GRAPH_URL}{path}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()

def graph_private_download(path: str) -> bytes:
    token = get_onedrive_token_private()
    response = requests.get(
        f"{GRAPH_URL}{path}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
    )
    response.raise_for_status()
    return response.content

# @mcp.tool()
# def list_onedrive_folder_private(folder_path: str = "/") -> list[dict]:
#     """List files in a private OneDrive folder. Use '/' for root or '/FolderName/SubFolder'."""
#     try:
#         if folder_path.strip() == "/":
#             data = graph_private("/me/drive/root/children")
#         else:
#             encoded = folder_path.strip("/").replace(" ", "%20")
#             data = graph_private(f"/me/drive/root:/{encoded}:/children")
#         results = []
#         for f in data.get("value", []):
#             results.append({
#                 "name": f["name"],
#                 "id": f["id"],
#                 "size_kb": round(f.get("size", 0) / 1024, 1),
#                 "is_folder": "folder" in f,
#                 "modified": f.get("lastModifiedDateTime", ""),
#             })
#         return results
#     except Exception as e:
#         return [{"error": str(e)}]

@mcp.tool()
def list_onedrive_folder_private(folder_path: str = "/") -> list[dict]:
    """List files in a private OneDrive folder."""
    try:
        results = []
        
        if folder_path.strip() == "/":
            next_link = "https://graph.microsoft.com/v1.0/me/drive/root/children"
        else:
            encoded = folder_path.strip("/").replace(" ", "%20")
            next_link = f"https://graph.microsoft.com/v1.0/me/drive/root:/{encoded}:/children"
        
        token = get_onedrive_token_private()
        
        while next_link:
            response = requests.get(
                next_link,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=30,
            )
            response.raise_for_status()
            data = response.json()
            
            for f in data.get("value", []):
                results.append({
                    "name": f["name"],
                    "id": f["id"],
                    "size_kb": round(f.get("size", 0) / 1024, 1),
                    "is_folder": "folder" in f,
                    "modified": f.get("lastModifiedDateTime", ""),
                })
            
            next_link = data.get("@odata.nextLink")
        
        return results if results else [{"message": "Folder is empty"}]

    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def list_shared_with_me_onedrive() -> list[dict]:
    """List all files and folders shared with your Microsoft account."""
    try:
        data = graph_private("/me/drive/sharedWithMe")
        results = []
        for f in data.get("value", []):
            results.append({
                "name": f["name"],
                "id": f["id"],
                "size_kb": round(f.get("size", 0) / 1024, 1),
                "shared_by": f.get("remoteItem", {})
                              .get("shared", {})
                              .get("owner", {})
                              .get("user", {})
                              .get("displayName", "unknown"),
                "modified": f.get("lastModifiedDateTime", ""),
            })
        return results if results else [{"message": "Nothing shared with you"}]
    except Exception as e:
        return [{"error": str(e)}]

@mcp.tool()
def read_onedrive_pdf_private(item_id: str, max_pages: int = 10) -> str:
    """Read a private OneDrive PDF by item ID."""
    try:
        content = graph_private_download(f"/me/drive/items/{item_id}/content")
        return extract_pdf_text(content, max_pages)
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def read_onedrive_text_private(item_id: str) -> str:
    """Read a private OneDrive text file by item ID."""
    try:
        content = graph_private_download(f"/me/drive/items/{item_id}/content")
        return content.decode("utf-8")
    except Exception as e:
        return f"Error: {e}"

@mcp.tool()
def search_onedrive_folder_private(folder_path: str, query: str) -> list[dict]:
    """Search for a keyword across all PDFs in a private OneDrive folder."""
    try:
        files = list_onedrive_folder_private(folder_path)
        if files and "error" in files[0]:
            return files
        results = []
        for f in files:
            if f["name"].endswith(".pdf"):
                text = read_onedrive_pdf_private(f["id"], max_pages=50)
                if query.lower() in text.lower():
                    idx = text.lower().index(query.lower())
                    results.append({
                        "file": f["name"],
                        "snippet": text[max(0, idx - 100):idx + 200],
                    })
        return results
    except Exception as e:
        return [{"error": str(e)}]


# In server.py — add after the private Google Drive tools

@mcp.tool()
def list_shared_with_me_gdrive() -> list[dict]:
    """List all files and folders shared with your Google account."""
    try:
        service = get_gdrive_service_private()
        results = []
        page_token = None
        while True:
            response = service.files().list(
                q="sharedWithMe=true and trashed=false",
                fields="nextPageToken, files(id, name, mimeType, size, modifiedTime, owners)",
                pageToken=page_token,
            ).execute()
            for f in response.get("files", []):
                results.append({
                    "name": f["name"],
                    "id": f["id"],
                    "type": f["mimeType"].split(".")[-1],
                    "size_kb": round(int(f.get("size", 0)) / 1024, 1),
                    "shared_by": f.get("owners", [{}])[0].get("emailAddress", "unknown"),
                    "modified": f.get("modifiedTime", ""),
                })
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return results
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def list_shared_with_me_onedrive() -> list[dict]:
    """List all files and folders shared with your Microsoft account."""
    try:
        token = get_onedrive_token_private()
        results = []
        next_link = "https://graph.microsoft.com/v1.0/me/drive/sharedWithMe"
        
        while next_link:
            response = requests.get(
                next_link,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=30,
            )
            response.raise_for_status()
            data = response.json()
            
            for f in data.get("value", []):
                results.append({
                    "name": f["name"],
                    "id": f["id"],
                    "size_kb": round(f.get("size", 0) / 1024, 1),
                    "shared_by": f.get("remoteItem", {})
                                  .get("shared", {})
                                  .get("owner", {})
                                  .get("user", {})
                                  .get("displayName", "unknown"),
                    "modified": f.get("lastModifiedDateTime", ""),
                })
            
            next_link = data.get("@odata.nextLink")
        
        return results if results else [{"message": "Nothing shared with you"}]
    except Exception as e:
        return [{"error": str(e)}]



@mcp.tool()
def get_gdrive_document_bytes_public(link: str) -> dict:
    """Return raw document metadata and bytes for a public Google Drive file.
    
    Useful when the client wants the raw bytes for image analysis.
    """
    try:
        content = download_file(get_gdrive_download_url(link))
        filename = "gdrive_file"
        file_id = get_gdrive_file_id(link)
        return {"filename": f"gdrive_{file_id}", "filetype": "unknown", "content": content}
    except Exception as e:
        return {"error": str(e)}


_TOOLS = {
    "list_documents": list_documents,
    "read_local_file": read_local_file,
    "read_local_pdf": read_local_pdf,
    "search_local_documents": search_local_documents,
    "list_gdrive_folder_public": list_gdrive_folder_public,
    "read_gdrive_pdf_public": read_gdrive_pdf_public,
    "read_gdrive_text_public": read_gdrive_text_public,
    "search_gdrive_pdf_public": search_gdrive_pdf_public,
    "read_gdrive_folder_pdf_public": read_gdrive_folder_pdf_public,
    "list_gdrive_folder_private": list_gdrive_folder_private,
    "read_gdrive_pdf_private": read_gdrive_pdf_private,
    "read_gdrive_text_private": read_gdrive_text_private,
    "search_gdrive_folder_private": search_gdrive_folder_private,
    "list_onedrive_folder_public": list_onedrive_folder_public,
    "read_onedrive_pdf_public": read_onedrive_pdf_public,
    "read_onedrive_text_public": read_onedrive_text_public,
    "read_onedrive_folder_pdf_public": read_onedrive_folder_pdf_public,
    "search_onedrive_folder_public": search_onedrive_folder_public,
    "list_onedrive_folder_private": list_onedrive_folder_private,
    "list_shared_with_me_onedrive": list_shared_with_me_onedrive,
    "read_onedrive_pdf_private": read_onedrive_pdf_private,
    "read_onedrive_text_private": read_onedrive_text_private,
    "search_onedrive_folder_private": search_onedrive_folder_private,
    "list_shared_with_me_gdrive": list_shared_with_me_gdrive,
    "list_shared_with_me_onedrive": list_shared_with_me_onedrive,
    "get_gdrive_document_bytes_public": get_gdrive_document_bytes_public,
    "list_mongo_documents": list_mongo_documents,
    "read_mongo_text": read_mongo_text,
    "read_mongo_pdf": read_mongo_pdf,
    "get_mongo_document_bytes": get_mongo_document_bytes,
    "search_mongo_documents": search_mongo_documents,
}


@app.get(f"{MOUNT}/health")
async def _health():
    return {"status": "ok"}


@app.get(f"{MOUNT}/tools")
async def _list_tools():
    return {"tools": list(_TOOLS.keys())}


@app.get(f"{MOUNT}/config")
async def _get_config():
    # Return the effective runtime config (without revealing secrets in logs)
    return {
        "MONGO_URI": SERVER_CONFIG.get("MONGO_URI"),
        "DB_NAME": SERVER_CONFIG.get("DB_NAME"),
        "COLLECTION_NAME": SERVER_CONFIG.get("COLLECTION_NAME"),
        "GOOGLE_API_KEY": SERVER_CONFIG.get("GOOGLE_API_KEY"),
    }


@app.post(f"{MOUNT}/config")
async def _set_config(req: Request):
    """Update server-side Mongo configuration at runtime.

    Expected JSON body: {"MONGO_URI": "...", "DB_NAME": "...", "COLLECTION_NAME": "..."}
    Any missing keys are left unchanged.
    """
    payload = await req.json()
    allowed = ["MONGO_URI", "DB_NAME", "COLLECTION_NAME", "GOOGLE_API_KEY"]
    updated = {}
    for k in allowed:
        if k in payload and payload[k]:
            SERVER_CONFIG[k] = payload[k]
            updated[k] = payload[k]
    return {"status": "ok", "updated": updated}


@app.post(f"{MOUNT}/call")
async def _call_tool(req: Request):
    payload = await req.json()
    name = payload.get("tool")
    args = payload.get("args", [])
    kwargs = payload.get("kwargs", {})
    if name not in _TOOLS:
        return JSONResponse({"error": "unknown tool"}, status_code=400)
    try:
        res = _TOOLS[name](*args, **kwargs)
        # If result contains raw bytes, encode them in base64 for transport
        if isinstance(res, dict) and "content" in res and isinstance(res["content"], (bytes, bytearray)):
            res = res.copy()
            res["content"] = base64.b64encode(bytes(res["content"])).decode("ascii")
            res["_content_base64"] = True
        return JSONResponse(res)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


# Server runner helper
def run_server(host: str = "127.0.0.1", port: int = 8001):
    """Start an ASGI server for the MCP app in a background thread.

    Returns the Thread object.
    """
    try:
        import uvicorn
        import threading

        def _run():
            uvicorn.run(app, host=host, port=port, log_level="info")

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        return thread
    except Exception as e:
        raise


if __name__ == "__main__":
    # Run the MCP server directly when invoked as a script.
    import argparse
    import uvicorn
    import time

    parser = argparse.ArgumentParser(description="Run the Mongo MCP FastAPI server")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind the server to")
    parser.add_argument("--port", type=int, default=8001, help="Port to bind the server to")
    parser.add_argument("--background", action="store_true", help="Run server in a background thread")
    args = parser.parse_args()

    if args.background:
        th = run_server(host=args.host, port=args.port)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    else:
        # Run in the foreground (blocking) so user can control the process directly
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
