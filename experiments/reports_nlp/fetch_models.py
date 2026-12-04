# Downloads the candidate embedding models into the Hugging Face cache.
import sys, time
from sentence_transformers import SentenceTransformer
MODELS = sys.argv[1:]
for m in MODELS:
    t = time.time()
    try:
        SentenceTransformer(m, device="cpu")
        print("OK", m, round(time.time() - t), "s", flush=True)
    except Exception as e:
        print("FAIL", m, type(e).__name__, str(e)[:300], flush=True)
