"""The embedding model is loaded in the background at startup when `memory.vector_store.warm_embedder` is on, so the first
search does not wait 4 to 6 s for it (traces 0697b501 and fd6ec4c9)."""
import asyncio

from pai.config.models.memory import VectorStoreConfig
from pai.memory.vector_store import VectorStore


def test_warmup_is_off_by_default_and_on_in_the_committed_config():
    assert VectorStoreConfig().warm_embedder is False
    import yaml
    cfg = yaml.safe_load(open("config/config.yaml"))
    assert cfg["memory"]["vector_store"]["warm_embedder"] is True


async def test_warm_loads_the_embedder_once_and_never_raises(tmp_path):
    vs = VectorStore(persistence_path=str(tmp_path / "c"), collection_name="warm_test", embedding_model="m")
    await vs.initialize()
    loads = []
    vs._load_embedder = lambda: (loads.append(1), setattr(vs, "embed_fn", object()))
    await asyncio.gather(vs.warm(), vs.warm())
    assert loads == [1] and vs.embed_fn is not None
    await vs.shutdown()


async def test_a_failed_warmup_is_logged_not_raised(tmp_path):
    vs = VectorStore(persistence_path=str(tmp_path / "c2"), collection_name="warm_test", embedding_model="m")
    await vs.initialize()
    def boom(): raise RuntimeError("no weights")
    vs._load_embedder = boom
    await vs.warm()                      # must not raise; the first search will try again
    assert vs.embed_fn is None
    await vs.shutdown()
