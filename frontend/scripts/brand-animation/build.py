"""Render anim.html through headless Edge and assemble the GIFs.

  build.py preview <mode> t1,t2,...   -> out/preview-<mode>.png (contact sheet)
  build.py gif <mode> <out.gif>       -> the animation

  mode: login  transparent, for the login panel  -> public/images/login-hero.gif
        brand  opaque, grid + logo lockup         -> public/logos/brand-animation.gif

Needs Pillow and Microsoft Edge (renders the canvas, so Persian is shaped by
the browser). Run from anywhere, e.g.
  python scripts/brand-animation/build.py gif login public/images/login-hero.gif
"""
import base64
import io
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
OUT.mkdir(exist_ok=True)
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
FONTS = (HERE.parents[1] / "public" / "fonts").as_uri()
BG = (0x00, 0x33, 0x8F)
STEP = 0.07


def render(mode: str, frames: str | None = None, scale: float = 1.5) -> list[Image.Image]:
    url = f"{(HERE / 'anim.html').as_uri()}?mode={mode}&scale={scale}&step={STEP}&fonts={FONTS}"
    if frames:
        url += f"&frames={frames}"
    out = subprocess.run(
        [EDGE, "--headless=new", "--disable-gpu", "--allow-file-access-from-files",
         "--virtual-time-budget=600000", "--dump-dom", url],
        capture_output=True, timeout=900,
    ).stdout.decode("utf-8", "replace")
    urls = re.findall(r"data:image/png;base64,([A-Za-z0-9+/=]+)", out)
    if not urls:
        sys.exit("no frames rendered:\n" + out[:2000])
    return [Image.open(io.BytesIO(base64.b64decode(u))).convert("RGB") for u in urls]


def preview(mode: str, frames: str) -> None:
    ims = render(mode, frames)
    w, h = ims[0].size
    cols = 3
    th = (w // 2, h // 2)
    sheet = Image.new("RGB", (th[0] * cols, th[1] * ((len(ims) + cols - 1) // cols)), "white")
    for i, im in enumerate(ims):
        sheet.paste(im.resize(th, Image.LANCZOS), ((i % cols) * th[0], (i // cols) * th[1]))
    sheet.save(OUT / f"preview-{mode}.png")
    ims[-1].save(OUT / f"frame-{mode}.png")
    print("ok", len(ims))


def gif(mode: str, dest: str) -> None:
    ims = render(mode)
    # one shared palette for every frame, so colours do not shimmer between frames;
    # index 255 is reserved for the blueprint blue (transparent in the login cut).
    sample = Image.new("RGB", (ims[0].width, ims[0].height * 6))
    for k, i in enumerate(range(0, len(ims), max(1, len(ims) // 6))[:6]):
        sample.paste(ims[i], (0, ims[0].height * k))
    pal = sample.quantize(colors=255, method=Image.Quantize.MEDIANCUT).getpalette()[: 255 * 3] + list(BG)
    pal_img = Image.new("P", (1, 1))
    pal_img.putpalette(pal)
    bg = Image.new("RGB", ims[0].size, BG)
    frames = []
    for im in ims:
        q = im.quantize(palette=pal_img, dither=Image.Dither.NONE)
        exact_bg = ImageChops.difference(im, bg).convert("L").point(lambda v: 255 if v == 0 else 0)
        q.paste(255, mask=exact_bg)
        frames.append(q)
    opts = dict(save_all=True, append_images=frames[1:], duration=int(STEP * 1000), loop=0, optimize=False)
    if mode == "login":
        # Clear-to-transparent (2) only after a frame whose successor uncovers
        # pixels; otherwise draw over it (1), which lets frames be stored as deltas.
        clear = [f.point(lambda v: 255 if v == 255 else 0, "L") for f in frames]
        disposal = []
        for i in range(len(frames)):
            nxt = clear[(i + 1) % len(frames)]
            uncovered = ImageChops.subtract(nxt, clear[i]).getbbox() is not None
            disposal.append(2)  # mixing 1 and 2 decoded wrong in some frames: always clear
        opts.update(transparency=255, disposal=disposal)
        print("disposal-2 frames:", disposal.count(2), "of", len(disposal))
    frames[0].save(dest, **opts)
    print("ok", len(frames), "frames", round(Path(dest).stat().st_size / 1e6, 2), "MB")
    verify(dest, frames, transparent=mode == "login")


def verify(dest: str, expected: list[Image.Image], transparent: bool) -> None:
    """Decode the GIF as a browser would and compare every frame with its source."""
    def rgba(p: Image.Image) -> Image.Image:
        p = p.copy()
        if transparent:
            p.info["transparency"] = 255
        return p.convert("RGBA")

    gif_im = Image.open(dest)
    bad = 0
    elapsed = 0
    step_ms = int(STEP * 1000)
    # identical consecutive frames are merged on save (durations added), so each
    # decoded frame is matched to the source frame at its start time
    for k in range(gif_im.n_frames):
        gif_im.seek(k)
        want = expected[elapsed // step_ms]
        elapsed += gif_im.info["duration"]
        got, exp = gif_im.convert("RGBA"), rgba(want)
        # only compare what is visible: transparent pixels may hold any colour
        ga, ea = got.getchannel("A"), exp.getchannel("A")
        if ImageChops.difference(ga, ea).getbbox() or ImageChops.difference(
                Image.composite(got, Image.new("RGBA", got.size), ea),
                Image.composite(exp, Image.new("RGBA", exp.size), ea)).getbbox():
            bad += 1
    print(f"verify: {gif_im.n_frames} stored frames, {elapsed} ms,",
          "all match the source" if not bad else f"{bad} differ")


if __name__ == "__main__":
    cmd, mode = sys.argv[1], sys.argv[2]
    if cmd == "preview":
        preview(mode, sys.argv[3])
    else:
        gif(mode, sys.argv[3])
