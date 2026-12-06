import sys, re, importlib.util, statistics as st
from pathlib import Path
from pypdf import PdfReader

spec = importlib.util.spec_from_file_location("vs", "backend/scripts/03_vector_store.py")
vs = importlib.util.module_from_spec(spec); spec.loader.exec_module(vs)
col = vs.get_vector_collection()
N = col.count()

def passages(path):
    out = []
    for i, page in enumerate(PdfReader(str(path)).pages, 1):
        text = re.sub(r"\s+", " ", page.extract_text() or "").strip()
        for j in range(0, len(text), 450):
            chunk = text[j:j + 450]
            if len(chunk) > 80:
                out.append((i, chunk))
    return out

files = []
for arg in sys.argv[1:]:
    p = Path(arg).expanduser()
    files += sorted(p.glob("*.pdf")) if p.is_dir() else [p]

for f in files:
    ps = passages(f)
    print("\n=== %s | passages: %d" % (f.name, len(ps)))
    if not ps:
        print("   (no readable text)"); continue
    zs, tops, gaps = [], [], []
    best = {}
    for page, chunk in ps[:12]:
        r = col.query(query_texts=["query: " + chunk], n_results=N,
                      include=["metadatas", "distances"])
        sims = [1 - d for d in r["distances"][0]]
        mu, sd = st.mean(sims), st.pstdev(sims) or 1e-9
        z = (sims[0] - mu) / sd
        zs.append(z); tops.append(sims[0]); gaps.append(sims[0] - sims[4])
        for m, s in list(zip(r["metadatas"][0], sims))[:3]:
            k = (m.get("domain"), m.get("section_number"), (m.get("section_title") or "")[:35])
            best[k] = max(best.get(k, 0), s)
    print("   max_z=%.2f  mean_z=%.2f  top_sim=%.3f  top1-top5 gap=%.3f" %
          (max(zs), st.mean(zs), max(tops), max(gaps)))
    for k, s in sorted(best.items(), key=lambda x: -x[1])[:4]:
        print("   %.3f  %s sec %s  %s" % (s, k[0], k[1], k[2]))
