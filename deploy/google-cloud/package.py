"""Create a self-contained Cloud Shell upload without the local database or secrets."""
import io
from pathlib import Path
import tarfile


ROOT = Path(__file__).resolve().parents[2]
MODELS = (
    "models/yolov5n-face.onnx",
    "models/yolov5n-face.onnx.data",
    "models/buffalo_l/w600k_r50.onnx",
)


def add_text(archive, name, content):
    data = content.encode("utf-8")
    info = tarfile.TarInfo(name)
    info.size = len(data)
    archive.addfile(info, io.BytesIO(data))


def package():
    output = ROOT / "attendance-gcp.tar.gz"
    for model in MODELS:
        if not (ROOT / model).stat().st_size:
            raise ValueError(f"Empty model file: {model}")
    # Only this isolated build context includes the models. Local Compose uses mounts.
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    dockerfile += """
COPY models ./models
RUN python -c "from src.core.face_pipeline import FacePipeline; FacePipeline()"
"""
    source = [p.relative_to(ROOT) for p in sorted((ROOT / "src").rglob("*"))
              if p.suffix in {".py", ".html", ".css", ".js"}
              and "tests" not in p.parts and not p.name.startswith("test_")]
    with tarfile.open(output, "w:gz", compresslevel=1) as archive:
        # A distinct entry point prevents the instructions from running an older
        # archive whose deploy.sh could provision a second, paid SQL instance.
        add_text(archive, "cloud-run.sh", Path(__file__).with_name("deploy.sh").read_text(encoding="utf-8"))
        add_text(archive, "app/Dockerfile", dockerfile)
        for path in [Path("requirements.txt"), *source, *map(Path, MODELS)]:
            archive.add(ROOT / path, arcname=f"app/{path.as_posix()}", recursive=False)
    print(f"{output} ({output.stat().st_size / 1024**2:.1f} MiB)")


if __name__ == "__main__":
    package()
