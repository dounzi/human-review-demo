# human-review-demo

Petit service de commandes (FastAPI + SQLite) servant de terrain d'essai à
[human-review-skills](https://github.com/dounzi/human-review-skills) : une feature y est
développée par l'IA de bout en bout, puis livrée en stack de PRs relisibles avec guide de
lecture, doc durable et quiz de compréhension.

```bash
pip install -r requirements.txt
pytest
uvicorn app.api:create_app --factory
```
