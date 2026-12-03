from functools import cached_property


DEFAULT_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"
# 질의·문서 앞에 붙이는 지시어가 필요한 모델(#77 후보). 모두 384차원이어야 색인 스키마와 맞는다.
PREFIXES = {"intfloat/multilingual-e5-small": ("query: ", "passage: ")}


class LocalEmbeddings:
    def __init__(self, model_name: str = DEFAULT_MODEL):
        self.model_name = model_name
        self.query_prefix, self.passage_prefix = PREFIXES.get(model_name, ("", ""))

    @cached_property
    def _model(self):
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(self.model_name)

    @property
    def tokenizer(self):
        return self._model.tokenizer

    def _encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._model.encode(texts, normalize_embeddings=True, convert_to_numpy=True)
        if vectors.shape != (len(texts), 384):
            raise ValueError("모델은 문서마다 384차원 임베딩을 반환해야 합니다.")
        return vectors.tolist()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode([self.passage_prefix + text for text in texts])

    def embed_query(self, text: str) -> list[float]:
        return self._encode([self.query_prefix + text])[0]
