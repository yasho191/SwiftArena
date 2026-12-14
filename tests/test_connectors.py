import asyncio

from swiftannotate.connectors import PerLoop


class Client:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


def test_each_event_loop_gets_one_client_closed_when_the_loop_ends() -> None:
    clients = PerLoop(Client, close=Client.close)

    async def twice() -> Client:
        first, second = await clients.get(), await clients.get()
        assert first is second
        assert not first.closed
        return first

    runs = [asyncio.run(twice()) for _ in range(2)]

    assert runs[0] is not runs[1]
    assert [client.closed for client in runs] == [True, True]


def test_a_client_without_close_is_left_open() -> None:
    clients = PerLoop(Client)

    client = asyncio.run(clients.get())

    assert not client.closed
