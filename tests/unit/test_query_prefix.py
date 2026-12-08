from unittest.mock import Mock

import numpy as np

from vast_rag.core.embeddings import EmbeddingService


def test_query_prefix_and_document_embeddings_have_separate_cache_keys(monkeypatch):
    model = Mock()
    model.get_sentence_embedding_dimension.return_value = 3
    model.encode.side_effect = [np.ones(3), np.zeros(3), np.full((1, 3), 2)]
    monkeypatch.setattr("vast_rag.core.embeddings.SentenceTransformer", lambda _: model)
    service = EmbeddingService()
    assert np.all(service.encode_text("clush") == 1)
    assert np.all(service.encode_text("clush", query_prefix="Search: ") == 0)
    assert np.all(service.encode_batch(["clush"])[0] == 2)
    assert np.all(service.encode_text("clush") == 1)
    assert np.all(service.encode_text("clush", query_prefix="Search: ") == 0)
    assert [call.args[0] for call in model.encode.call_args_list] == ["clush", "Search: clush", ["clush"]]
