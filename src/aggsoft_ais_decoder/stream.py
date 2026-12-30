"""Continuous NMEA AIS stream decoding.

This module adds a streaming layer on top of :class:`AISDecoderClient` for
feeds where NMEA sentences arrive one line at a time: log files, TCP sockets,
serial receivers, and so on.  It ignores blank and malformed lines instead of
raising, reassembles multipart sentences, and keeps counters in
:class:`StreamStats`.
"""

import asyncio
from typing import AsyncIterable, AsyncIterator, Iterable, Union

from pydantic import BaseModel

from .client import AISDecoderClient
from .constants import AIS_MESSAGE_PREFIXES
from .exceptions import AISDecodeError
from .models import AISDecodeResponse


class StreamStats(BaseModel):
    """Counters for a stream decoding session.

    ``lines_read`` counts every line handed to the decoder, including blank
    and malformed lines.  ``multipart_dropped`` counts fragment lines that
    were discarded because their group never completed.
    """

    lines_read: int = 0
    blank_lines: int = 0
    malformed_lines: int = 0
    messages_complete: int = 0
    decoded_ok: int = 0
    decoded_failed: int = 0
    multipart_dropped: int = 0


def _parse_sentence(line: str):
    """Return ``(prefix, total, fragment, sequence, channel)`` or ``None``."""
    if not any(line.startswith(prefix) for prefix in AIS_MESSAGE_PREFIXES):
        return None

    fields = line.split(",")
    if len(fields) < 6:
        return None

    try:
        total = int(fields[1])
        fragment = int(fields[2])
    except ValueError:
        return None

    if total < 1 or fragment < 1 or fragment > total:
        return None

    sequence = fields[3].strip()
    channel = fields[4].strip()
    return fields[0], total, fragment, sequence, channel


class NMEAStreamDecoder:
    """Decode a continuous stream of NMEA AIS lines.

    Parameters
    ----------
    client:
        Client used to decode complete messages.  It is called once per
        complete message with a list of sentences ordered by fragment number.
    max_pending_lines:
        Maximum number of fragment lines kept while waiting for multipart
        sentences to complete.  The oldest incomplete group is dropped when
        the limit is exceeded.
    delay:
        Optional pause (in seconds) applied between two decode calls, to be
        considerate with the aggsoft.com service.

    Error handling
    ---------------
    Malformed lines are skipped silently and counted in
    ``stats.malformed_lines``.  A decode failure (``AISDecodeError``,
    including ``InvalidMessageError``, ``NetworkError`` and ``ParseError``)
    is converted into an ``AISDecodeResponse(success=False)`` which is
    yielded and counted in ``stats.decoded_failed``; the stream then
    continues.  A response returned by the client with ``success=False`` is
    counted the same way.
    """

    def __init__(
        self,
        client: AISDecoderClient,
        *,
        max_pending_lines: int = 64,
        delay: float = 0.0,
    ) -> None:
        if max_pending_lines < 1:
            raise ValueError("max_pending_lines must be at least 1")
        if delay < 0:
            raise ValueError("delay must not be negative")
        self._client = client
        self._max_pending_lines = max_pending_lines
        self._delay = delay
        self._stats = StreamStats()
        self._pending: dict[tuple[str, str, str], dict] = {}

    @property
    def stats(self) -> StreamStats:
        return self._stats

    async def _iter_lines(
        self, lines: Union[Iterable[str], AsyncIterable[str]]
    ) -> AsyncIterator[str]:
        if isinstance(lines, str):
            lines = [lines]

        if hasattr(lines, "__aiter__"):
            async for chunk in lines:
                for line in self._split_chunk(chunk):
                    yield line
        else:
            for chunk in lines:
                for line in self._split_chunk(chunk):
                    yield line

    @staticmethod
    def _split_chunk(chunk: str) -> list[str]:
        if chunk == "":
            return [""]
        return chunk.splitlines()

    def _drop_pending(self, key) -> None:
        group = self._pending.pop(key, None)
        if group is not None:
            self._stats.multipart_dropped += len(group["fragments"])

    def _drop_on_overflow(self) -> None:
        total_pending = sum(len(group["fragments"]) for group in self._pending.values())
        while total_pending > self._max_pending_lines and self._pending:
            oldest = next(iter(self._pending))
            group = self._pending.pop(oldest)
            dropped = len(group["fragments"])
            self._stats.multipart_dropped += dropped
            total_pending -= dropped

    def _flush_pending(self) -> None:
        for key in list(self._pending):
            self._drop_pending(key)

    def _accept_line(self, raw_line: str) -> list[list[str]]:
        """Register one line and return complete messages ready to decode."""
        line = raw_line.strip()
        self._stats.lines_read += 1

        if not line:
            self._stats.blank_lines += 1
            return []

        parsed = _parse_sentence(line)
        if parsed is None:
            self._stats.malformed_lines += 1
            return []

        prefix, total, fragment, sequence, channel = parsed

        if total == 1:
            return [[line]]

        key = (prefix, sequence, channel)
        group = self._pending.get(key)
        if group is not None and group["total"] != total:
            self._drop_pending(key)
            group = None

        if group is None:
            group = {"total": total, "fragments": {}}
            self._pending[key] = group

        group["fragments"][fragment] = line

        if len(group["fragments"]) == total:
            self._pending.pop(key)
            return [
                [group["fragments"][index] for index in range(1, total + 1)]
            ]

        self._drop_on_overflow()
        return []

    async def _decode(self, message_lines: list[str]) -> AsyncIterator[AISDecodeResponse]:
        self._stats.messages_complete += 1
        try:
            response = await self._client.decode(message_lines)
        except AISDecodeError as exc:
            self._stats.decoded_failed += 1
            yield AISDecodeResponse(
                success=False,
                raw_message="\n".join(message_lines),
                error=str(exc),
            )
            return

        if response.success:
            self._stats.decoded_ok += 1
        else:
            self._stats.decoded_failed += 1
        yield response

    async def decode_stream(
        self,
        lines: Union[Iterable[str], AsyncIterable[str]],
    ) -> AsyncIterator[AISDecodeResponse]:
        """Yield one response per complete message found in ``lines``.

        ``lines`` may be a regular iterable or an async iterable of strings.
        Each string may contain one or several lines separated by ``\\n`` or
        ``\\r\\n``.  Pending incomplete fragments are discarded when the
        stream ends.
        """
        decode_calls = 0
        try:
            async for line in self._iter_lines(lines):
                for message_lines in self._accept_line(line):
                    if decode_calls > 0 and self._delay > 0:
                        await asyncio.sleep(self._delay)
                    async for response in self._decode(message_lines):
                        yield response
                    decode_calls += 1
        finally:
            self._flush_pending()


async def decode_nmea_stream(
    lines: Union[Iterable[str], AsyncIterable[str]],
    *,
    client: AISDecoderClient | None = None,
    max_pending_lines: int = 64,
    delay: float = 0.0,
) -> AsyncIterator[AISDecodeResponse]:
    """Decode a stream of NMEA lines in one call.

    If ``client`` is omitted, a temporary :class:`AISDecoderClient` is created
    and closed when the stream ends.  When a client is provided, it is left
    open for the caller to manage.
    """
    if client is not None:
        decoder = NMEAStreamDecoder(
            client, max_pending_lines=max_pending_lines, delay=delay
        )
        async for response in decoder.decode_stream(lines):
            yield response
        return

    async with AISDecoderClient() as owned_client:
        decoder = NMEAStreamDecoder(
            owned_client, max_pending_lines=max_pending_lines, delay=delay
        )
        async for response in decoder.decode_stream(lines):
            yield response
