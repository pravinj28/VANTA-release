"""Measurement API: the real app (api.main.create_app) on 127.0.0.1:8000, but with no analysis runner
(a stored report starts no analysis) and photos written to paper_figures/b2_photos. Commits like the real server."""
import os, sys
from pathlib import Path
sys.path.insert(0, os.path.join(os.environ.get("VANTA_REPO", "VANTA"), "Backend"))
import uvicorn
from db.connection import SessionLocal
from api.main import create_app
app = create_app(session_factory=lambda: SessionLocal(), image_dir=str(Path(__file__).resolve().parents[1] / "b2_photos"))
uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
