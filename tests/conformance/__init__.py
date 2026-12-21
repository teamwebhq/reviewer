"""Conformance suites: behaviour every plugin of a kind must have.

To check a plugin, subclass the suite and provide the fixture it asks for, e.g.

    class TestMySandbox(SandboxConformance):
        @pytest.fixture
        async def provider(self):
            p = await load("sandbox", "my-sandbox", {...})
            yield p
            await p.aclose()
"""
