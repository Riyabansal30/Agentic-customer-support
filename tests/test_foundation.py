def test_foundation_imports():
    from fastapi import FastAPI
    import langgraph
    from langgraph.checkpoint.postgres import PostgresSaver

    assert FastAPI is not None
    assert langgraph is not None
    assert PostgresSaver is not None