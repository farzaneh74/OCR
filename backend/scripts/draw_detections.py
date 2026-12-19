"""Draw the detector's boxes on the stored sheets, to judge how well it finds them.

For each revision it reads the boxes the pipeline saved in `revisions.stages`
(`2_detection` -> `detections`), fetches the sheet from MinIO, draws the boxes
and saves the picture. The boxes are in the coordinates of the STRAIGHTENED
sheet, so the straightened copy (`minio_key_display`) is used when there is one;
otherwise the original, turned by `rotated_degrees_cw` if that is not zero.

Needs: pip install sqlalchemy psycopg2-binary minio pillow

Examples (from the host, with the dev stack's ports published):

  python draw_detections.py --out ./detections
  python draw_detections.py --out ./detections --limit 50 --status ready
  python draw_detections.py --out ./detections --label text --min-conf 0.3
  python draw_detections.py --out ./detections --revision 46 --revision 47

In the dev compose stack it needs no setup (settings come from .env):
  docker compose -f docker-compose.dev.yml run --rm draw-detections --limit 50
  -> pictures in deployment/detections

Connection settings come from flags, or from these environment variables:
  DATABASE_URL   postgresql+psycopg2://user:password@localhost:5437/dbname
                 (or PG_HOST, PG_PORT, PG_DBNAME, PG_USER, PG_PASSWORD)
  MINIO_ENDPOINT (localhost:9000)  MINIO_ACCESS_KEY  MINIO_SECRET_KEY
  MINIO_BUCKET (naghshekhani)  MINIO_SECURE (false)
The MinIO port is only reachable from the host if the compose file publishes it.
"""
from __future__ import annotations

import argparse
import io
import os
import sys
from pathlib import Path
from urllib.parse import quote

from minio import Minio
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import create_engine, text

PALETTE = {
    "title_block": (220, 38, 38),   # red
    "text": (37, 99, 235),          # blue
}
OTHER = (22, 163, 74)               # green, for any other label


def database_url_from_env() -> str | None:
    """DATABASE_URL, or one built from the application's own PG_* settings, so
    inside the compose stack the script needs no flags."""
    if os.getenv("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    if os.getenv("PG_USER"):
        return ("postgresql+psycopg2://{u}:{p}@{h}:{port}/{d}".format(
            u=quote(os.environ["PG_USER"], safe=""),
            p=quote(os.getenv("PG_PASSWORD", ""), safe=""),
            h=os.getenv("PG_HOST", "localhost"),
            port=os.getenv("PG_PORT", "5432"),
            d=os.getenv("PG_DBNAME", "naghshekhani")))
    return None


def colour(label: str) -> tuple[int, int, int]:
    return PALETTE.get(label, OTHER)


def fetch(client: Minio, bucket: str, key: str) -> Image.Image:
    response = client.get_object(bucket, key)
    try:
        data = response.read()
    finally:
        response.close()
        response.release_conn()
    image = Image.open(io.BytesIO(data))
    image.load()
    return image.convert("RGB")


def draw(image: Image.Image, detections: list[dict], *, labels: set[str] | None,
         min_conf: float) -> tuple[Image.Image, int]:
    canvas = image.copy()
    pen = ImageDraw.Draw(canvas)
    # Scale line width and text to the sheet: these scans are thousands of pixels wide.
    width = max(3, round(max(canvas.size) / 700))
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", width * 7)
    except OSError:
        font = ImageFont.load_default()
    drawn = 0
    for det in detections:
        label = det.get("label", "?")
        conf = float(det.get("conf") or 0)
        if (labels and label not in labels) or conf < min_conf:
            continue
        x1, y1, x2, y2 = det["box"]
        rgb = colour(label)
        # The title block the pipeline actually read gets a thicker frame.
        thick = width * 2 if det.get("is_selected_title_block") else width
        pen.rectangle([x1, y1, x2, y2], outline=rgb, width=thick)
        caption = f"#{det.get('idx', drawn)} {label} {conf:.2f}"
        left, top, right, bottom = pen.textbbox((x1, y1), caption, font=font)
        ty = max(0, y1 - (bottom - top) - 6)
        pen.rectangle([x1, ty, x1 + (right - left) + 8, ty + (bottom - top) + 6], fill=rgb)
        pen.text((x1 + 4, ty + 2), caption, fill=(255, 255, 255), font=font)
        drawn += 1
    return canvas, drawn


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path, help="folder for the pictures")
    ap.add_argument("--database-url", default=database_url_from_env())
    ap.add_argument("--minio-endpoint", default=os.getenv("MINIO_ENDPOINT", "localhost:9000"))
    ap.add_argument("--minio-access-key", default=os.getenv("MINIO_ACCESS_KEY", "minioadmin"))
    ap.add_argument("--minio-secret-key", default=os.getenv("MINIO_SECRET_KEY", "minioadmin"))
    ap.add_argument("--minio-bucket", default=os.getenv("MINIO_BUCKET", "naghshekhani"))
    ap.add_argument("--minio-secure", action="store_true",
                    default=os.getenv("MINIO_SECURE", "false").lower() in ("1", "true", "yes"))
    ap.add_argument("--revision", type=int, action="append", help="revision id (repeatable)")
    ap.add_argument("--status", help="only revisions with this status, e.g. ready or dirty")
    ap.add_argument("--limit", type=int, default=0,
                    help="stop after this many revisions (default 0 = all of them)")
    ap.add_argument("--skip-existing", action="store_true",
                    help="leave pictures that are already in --out, to resume a run")
    ap.add_argument("--label", action="append",
                    help="only draw this label (repeatable), e.g. title_block or text")
    ap.add_argument("--min-conf", type=float, default=0.0)
    ap.add_argument("--quality", type=int, default=85, help="JPEG quality of the output")
    args = ap.parse_args()

    if not args.database_url:
        ap.error("give --database-url or set DATABASE_URL")
    args.out.mkdir(parents=True, exist_ok=True)

    engine = create_engine(args.database_url)
    client = Minio(args.minio_endpoint, access_key=args.minio_access_key,
                   secret_key=args.minio_secret_key, secure=args.minio_secure)

    where, params = ["stages -> '2_detection' -> 'detections' IS NOT NULL"], {}
    if args.revision:
        where.append("id = ANY(:ids)")
        params["ids"] = args.revision
    if args.status:
        where.append("status = :status")
        params["status"] = args.status
    query = text(f"""
        SELECT id, source_filename, minio_key_original, minio_key_display,
               COALESCE(rotated_degrees_cw, 0) AS rotated,
               stages -> '2_detection' -> 'detections' AS detections
        FROM revisions
        WHERE {' AND '.join(where)}
        ORDER BY id DESC
        {"LIMIT :limit" if args.limit > 0 else ""}""")
    if args.limit > 0:
        params["limit"] = args.limit

    labels = set(args.label) if args.label else None
    done = failed = 0
    with engine.connect() as db:
        rows = db.execute(query, params).mappings().all()
    print(f"{len(rows)} revision(s) with saved detections")

    for row in rows:
        rid = row["id"]
        try:
            if row["minio_key_display"]:
                image = fetch(client, args.minio_bucket, row["minio_key_display"])
            else:
                image = fetch(client, args.minio_bucket, row["minio_key_original"])
                if row["rotated"]:  # the boxes are on the turned sheet
                    image = image.rotate(-row["rotated"], expand=True)
            stem = Path(row["source_filename"] or f"revision{rid}").stem
            target = args.out / f"{rid:06d}_{stem}.jpg"
            if args.skip_existing and target.exists():
                continue
            canvas, drawn = draw(image, row["detections"], labels=labels,
                                 min_conf=args.min_conf)
            canvas.save(target, quality=args.quality)
            print(f"  {rid}: {drawn} box(es) -> {target.name}")
            done += 1
        except Exception as exc:  # one bad sheet should not stop the batch
            failed += 1
            print(f"  {rid}: FAILED - {type(exc).__name__}: {exc}", file=sys.stderr)

    print(f"done: {done} saved, {failed} failed, in {args.out}")
    return 1 if failed and not done else 0


if __name__ == "__main__":
    raise SystemExit(main())
