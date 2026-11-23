import asyncio
import os
import pathlib
import tempfile
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("API_ID", "12345")
os.environ.setdefault("API_HASH", "test_hash")
os.environ.setdefault("BOT_TOKEN", "12345:test_token")

from pyrogram import Client, enums, raw
from pyrogram.types import InputMediaAudio
from bot import handlers, transfer


def make_wav(path):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x01\x00" * 16000)
    return path.read_bytes()


class WavUploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_original_wav_sent_as_audio_with_duration_and_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "song.WAV"
            original = make_wav(path)
            captured = []
            async def send_audio(chat_id, path, **kwargs):
                captured.append((chat_id, pathlib.Path(path).read_bytes(), kwargs))
                return "sent"
            client = SimpleNamespace(send_audio=AsyncMock(side_effect=send_audio), send_document=AsyncMock())
            result = await transfer.upload_media(client, 99, str(path), caption="hello",
                                                 file_name="song.WAV", force_document=True)
            self.assertEqual(result, "sent")
            self.assertEqual(captured[0][1], original)
            self.assertEqual(captured[0][2]["duration"], 2)
            self.assertEqual(captured[0][2]["file_name"], "song.WAV")
            client.send_document.assert_not_awaited()

    async def test_split_wav_parts_are_sent_as_documents_and_reassemble(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "song.wav"
            original = make_wav(path)
            parts = await transfer.split_video_ffmpeg(str(path), part_size=10000)
            client = SimpleNamespace(send_audio=AsyncMock(), send_document=AsyncMock())
            for item in parts:
                await transfer.upload_media(client, 99, item, wav_part=True)
            self.assertEqual(client.send_document.await_count, len(parts))
            client.send_audio.assert_not_awaited()
            self.assertEqual(b"".join(pathlib.Path(p).read_bytes() for p in parts), original)

    async def test_other_formats_keep_original_routing(self):
        client = SimpleNamespace(send_audio=AsyncMock(), send_document=AsyncMock(), send_video=AsyncMock())
        for path in ("song.mp3", "song.flac"):
            await transfer.upload_media(client, 99, path, duration=1)
        await transfer.upload_media(client, 99, "archive.zip")
        await transfer.upload_media(client, 99, "clip.mp4", force_document=True)
        self.assertEqual(client.send_audio.await_count, 2)
        self.assertEqual(client.send_document.await_count, 2)
        client.send_video.assert_not_awaited()

    async def test_real_pyrogram_builds_audio_attribute_with_wav_mime(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "sample.wav"
            original = make_wav(path)
            client = Client("wav_test", api_id=12345, api_hash="test_hash", in_memory=True)
            async def save_file(file, **kwargs):
                if file is None:
                    return None
                self.assertEqual(pathlib.Path(file).read_bytes(), original)
                return raw.types.InputFile(id=1, parts=1, name="sample.wav", md5_checksum="a" * 32)
            client.save_file = AsyncMock(side_effect=save_file)
            client.resolve_peer = AsyncMock(return_value=raw.types.InputPeerSelf())
            client.invoke = AsyncMock(side_effect=RuntimeError("intercept"))
            with self.assertRaisesRegex(RuntimeError, "intercept"):
                await transfer._send_by_ext(
                    client, 99, str(path), ".wav", {"caption": ""},
                    None, "original.wav", 2, 0, 0
                )
            request = client.invoke.await_args.args[0]
            self.assertIsInstance(request, raw.functions.messages.SendMedia)
            self.assertIn(request.media.mime_type, ("audio/wav", "audio/x-wav"))
            attrs = request.media.attributes
            audio = next(x for x in attrs if isinstance(x, raw.types.DocumentAttributeAudio))
            name = next(x for x in attrs if isinstance(x, raw.types.DocumentAttributeFilename))
            self.assertEqual(audio.duration, 2)
            self.assertEqual(name.file_name, "original.wav")

    async def test_detect_mime_even_without_wav_filename(self):
        media = SimpleNamespace(file_name="data.bin", mime_type="audio/wav")
        self.assertTrue(transfer.is_wav_media(SimpleNamespace(document=media)))
        self.assertFalse(transfer.is_wav_media(SimpleNamespace(document=SimpleNamespace(file_name="a.mp3", mime_type="audio/mpeg"))))


class WavRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        pathlib.Path("downloads").mkdir()
        wav = pathlib.Path("source.wav")
        self.wav_contents = make_wav(wav)
        self.status = SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())
        self.message = SimpleNamespace(from_user=SimpleNamespace(id=123, username="u"), text="")
        self.user = {"role": "free", "is_banned": False, "phone_session_string": None}
        self.wav_message = SimpleNamespace(
            id=12, media=enums.MessageMediaType.DOCUMENT, media_group_id=None, caption="test",
            document=SimpleNamespace(file_name="audio.WAV", mime_type="audio/x-wav", file_size=len(self.wav_contents)),
            text=None, video=None,
        )
        async def download(media, file_name, **kwargs):
            target = pathlib.Path(file_name)
            if str(file_name).endswith("/"):
                target = target / "sample.mp3"
            target.write_bytes(self.wav_contents)
            return str(target)
        self.client = SimpleNamespace(
            get_messages=AsyncMock(return_value=self.wav_message), download_media=AsyncMock(side_effect=download),
            send_audio=AsyncMock(return_value=object()), send_document=AsyncMock(),
            copy_message=AsyncMock(), copy_media_group=AsyncMock(),
            send_media_group=AsyncMock(), get_media_group=AsyncMock(),
        )
        self.patches = [
            patch.object(handlers, "get_user_bot", AsyncMock(return_value=None)),
            patch.object(handlers, "update_status", AsyncMock()),
            patch.object(handlers, "log_download"),
            patch.object(handlers, "get_audio_tags", AsyncMock(return_value=("", ""))),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def asyncTearDown(self):
        handlers.active_downloads.clear()
        handlers.active_sessions.clear()
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    async def run_public(self):
        return await handlers.download_handler(
            self.client, self.message, link_override="https://t.me/publicchannel/12",
            status_msg_override=self.status, skip_quota=True, user_override=self.user,
        )

    async def test_public_wav_document_is_reuploaded_as_audio(self):
        result = await self.run_public()
        self.assertIs(result, self.wav_message)
        self.client.copy_message.assert_not_awaited()
        self.client.download_media.assert_awaited_once()
        self.client.send_audio.assert_awaited_once()
        self.client.send_document.assert_not_awaited()
        self.assertEqual(self.client.send_audio.await_args.kwargs["file_name"], "audio.WAV")
        self.assertEqual(self.client.send_audio.await_args.kwargs["duration"], 2)

    async def test_private_wav_uses_user_session_and_audio_upload(self):
        self.user["phone_session_string"] = "synthetic"
        with patch.object(handlers, "get_user_client", AsyncMock(return_value=self.client)) as get_client:
            result = await handlers.download_handler(
                self.client, self.message, link_override="https://t.me/c/12345/12",
                status_msg_override=self.status, skip_quota=True, user_override=self.user,
            )
        self.assertIs(result, self.wav_message)
        get_client.assert_awaited_once_with(123, "synthetic")
        self.client.send_audio.assert_awaited_once()
        self.client.send_document.assert_not_awaited()

    async def test_wav_without_filename_uses_its_mime_type(self):
        self.wav_message.document.file_name = None
        self.wav_message.document.mime_type = "audio/wav"
        result = await self.run_public()
        self.assertIs(result, self.wav_message)
        self.client.copy_message.assert_not_awaited()
        self.client.send_audio.assert_awaited_once()
        requested = self.client.download_media.await_args.kwargs["file_name"]
        self.assertTrue(requested.endswith(".wav"))

    async def test_public_non_wav_keeps_direct_copy(self):
        self.wav_message.document.file_name = "file.pdf"
        self.wav_message.document.mime_type = "application/pdf"
        result = await self.run_public()
        self.assertIs(result, self.wav_message)
        self.client.copy_message.assert_awaited_once()
        self.client.download_media.assert_not_awaited()

    async def test_public_album_containing_wav_uses_audio_media(self):
        self.wav_message.media_group_id = "group"
        second = SimpleNamespace(
            id=13, media=enums.MessageMediaType.AUDIO, media_group_id="group", caption="",
            audio=SimpleNamespace(file_name="song.mp3", duration=2, performer="", title="", file_size=50),
            text=None,
        )
        self.client.get_media_group.return_value = [self.wav_message, second]
        result = await self.run_public()
        self.assertIs(result, self.wav_message)
        self.client.copy_media_group.assert_not_awaited()
        media = self.client.send_media_group.await_args.args[1]
        self.assertEqual(len(media), 2)
        self.assertTrue(all(isinstance(item, InputMediaAudio) for item in media))
        self.assertEqual(media[0].duration, 2)
        self.assertEqual(media[0].file_name, "audio.WAV")

    async def test_large_public_wav_parts_are_documents(self):
        pieces = []
        async def send_document(_chat_id, path, **_kwargs):
            pieces.append(pathlib.Path(path).read_bytes())
            return object()
        self.client.send_document.side_effect = send_document
        with patch.object(handlers, "BOT_MAX_FILE_SIZE", 10000), \
             patch.object(handlers, "PART_SAFE_SIZE", 10000), \
             patch.object(handlers, "check_user_premium", AsyncMock(return_value=False)):
            result = await self.run_public()
        self.assertIs(result, self.wav_message)
        self.assertGreater(len(pieces), 1)
        self.assertEqual(b"".join(pieces), self.wav_contents)
        self.client.send_audio.assert_not_awaited()

    async def test_telethon_download_keeps_original_wav_and_uploads_audio(self):
        file = SimpleNamespace(name="source.wav", ext=".bin", mime_type="audio/x-wav", size=len(self.wav_contents),
                               duration=0, width=0, height=0, performer="", title="")
        tl_message = SimpleNamespace(
            id=12, file=file, document=SimpleNamespace(mime_type="audio/x-wav", thumbs=None),
            audio=None, video=None, voice=None, gif=None, sticker=None,
            grouped_id=None, media=object(), message="caption",
        )
        tl_client = SimpleNamespace(get_messages=AsyncMock(return_value=[tl_message]))
        async def fast_download(_client, _message, path, _progress):
            pathlib.Path(path).write_bytes(self.wav_contents)
            return path
        user = {"role": "premium", "telethon_session_string": "synthetic"}
        with patch.object(handlers, "get_telethon_client", AsyncMock(return_value=tl_client)), \
             patch.object(handlers, "get_user_bot", AsyncMock(return_value=self.client)), \
             patch.object(handlers, "get_media_info", AsyncMock(return_value=(0, 0, 0))), \
             patch("bot.fasttelethon.download_file_fast", AsyncMock(side_effect=fast_download)) as download:
            result = await handlers._handle_telethon_download(
                client=self.client, user_id=123, user=user, link="https://t.me/c/12345/12",
                chat_id=12345, msg_id=12, is_private=True, is_bot_dm=False, is_bot_start=False,
                comment_id=None, thread_id=None, _ltype="private", _username="u", _cap_filters=[],
                _cap_append="", status=self.status, skip_quota=True, status_msg_override=self.status,
            )
        self.assertIs(result, tl_message)
        self.assertTrue(download.await_args.args[2].endswith(".wav"))
        self.client.send_audio.assert_awaited_once()
        self.assertEqual(self.client.send_audio.await_args.kwargs["file_name"], "source.wav")
        self.assertEqual(self.client.send_audio.await_args.kwargs["duration"], 2)
        self.client.send_document.assert_not_awaited()

    async def test_telethon_album_sends_wav_as_audio(self):
        def media(mid, name):
            file = SimpleNamespace(name=name, ext=".bin", mime_type="audio/x-wav", size=len(self.wav_contents),
                                   duration=0, width=0, height=0, performer="", title="")
            return SimpleNamespace(
                id=mid, file=file, document=SimpleNamespace(mime_type="audio/x-wav"),
                grouped_id=42, media=object(), message="caption",
            )
        first, second = media(12, "one.wav"), media(13, "two.wav")
        tl_client = SimpleNamespace(get_messages=AsyncMock(side_effect=[[first], [first, second]]))
        async def fast_download(_client, _message, path, _progress):
            pathlib.Path(path).write_bytes(self.wav_contents)
            return path
        user = {"role": "premium", "telethon_session_string": "synthetic"}
        with patch.object(handlers, "get_telethon_client", AsyncMock(return_value=tl_client)), \
             patch.object(handlers, "get_user_bot", AsyncMock(return_value=self.client)), \
             patch("bot.fasttelethon.download_file_fast", AsyncMock(side_effect=fast_download)):
            result = await handlers._handle_telethon_download(
                client=self.client, user_id=123, user=user, link="https://t.me/c/12345/12",
                chat_id=12345, msg_id=12, is_private=True, is_bot_dm=False, is_bot_start=False,
                comment_id=None, thread_id=None, _ltype="private", _username="u", _cap_filters=[],
                _cap_append="", status=self.status, skip_quota=True, status_msg_override=self.status,
            )
        self.assertIs(result, first)
        media = self.client.send_media_group.await_args.args[1]
        self.assertTrue(all(isinstance(item, InputMediaAudio) for item in media))
        self.assertEqual([item.file_name for item in media], ["one.wav", "two.wav"])
        self.assertEqual([item.duration for item in media], [2, 2])

    async def test_telethon_large_wav_parts_are_documents(self):
        file = SimpleNamespace(name="source.wav", ext=".wav", mime_type="audio/x-wav",
                               size=len(self.wav_contents), duration=0, width=0, height=0,
                               performer="", title="")
        tl_message = SimpleNamespace(
            id=12, file=file, document=SimpleNamespace(mime_type="audio/x-wav", thumbs=None),
            audio=None, video=None, voice=None, gif=None, sticker=None,
            grouped_id=None, media=object(), message="",
        )
        tl_client = SimpleNamespace(get_messages=AsyncMock(return_value=[tl_message]))
        async def fast_download(_client, _message, path, _progress):
            pathlib.Path(path).write_bytes(self.wav_contents)
            return path
        pieces = []
        async def send_document(_chat_id, path, **_kwargs):
            pieces.append(pathlib.Path(path).read_bytes())
            return object()
        self.client.send_document.side_effect = send_document
        user = {"role": "premium", "telethon_session_string": "synthetic"}
        with patch.object(handlers, "get_telethon_client", AsyncMock(return_value=tl_client)), \
             patch.object(handlers, "get_user_bot", AsyncMock(return_value=self.client)), \
             patch.object(handlers, "get_media_info", AsyncMock(return_value=(0, 0, 0))), \
             patch.object(handlers, "BOT_MAX_FILE_SIZE", 10000), \
             patch.object(handlers, "PART_SAFE_SIZE", 10000), \
             patch("bot.fasttelethon.download_file_fast", AsyncMock(side_effect=fast_download)):
            result = await handlers._handle_telethon_download(
                client=self.client, user_id=123, user=user, link="https://t.me/c/12345/12",
                chat_id=12345, msg_id=12, is_private=True, is_bot_dm=False, is_bot_start=False,
                comment_id=None, thread_id=None, _ltype="private", _username="u", _cap_filters=[],
                _cap_append="", status=self.status, skip_quota=True, status_msg_override=self.status,
            )
        self.assertIs(result, tl_message)
        self.assertGreater(len(pieces), 1)
        self.assertEqual(b"".join(pieces), self.wav_contents)
        self.client.send_audio.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
