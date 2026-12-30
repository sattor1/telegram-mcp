# Personal Telegram MCP

**English** · [Русский](README.ru.md)

Use your MCP client to search selected Telegram chats, catch up on unread messages,
read documents and transcribe voice notes on an Apple silicon Mac. You choose which
chats the client can read and where it can request changes. **Every change requires
your approval in a separate macOS dialog.**

The server communicates over stdio and stores your Telegram session and permissions
in macOS Keychain. The setup prompts and confirmation dialogs are in Russian.

## Quick start

You'll need macOS on Apple silicon, Python 3.13, [uv](https://docs.astral.sh/uv/)
and your own API ID and API hash from [my.telegram.org/apps](https://my.telegram.org/apps).
Use a trusted copy of this repository. The package named `telegram-mcp` on PyPI
belongs to a different project.

Run these commands from the repository root. Skip the second command if you
don't need speech transcription.

```sh
uv sync --locked
.venv/bin/python -m tg_mcp setup-model
./setup.command
```

Once the environment is ready, you can also open `setup.command` in Finder.

1. Enter your API ID, API hash, phone number with country code, Telegram login code
   and two-step verification password if prompted. Enter these only in your own
   terminal. The prompts hide your input.
2. At **Чтение** (read access), enter up to 50 comma-separated chat IDs from
   the list. Keep any minus signs. A blank line denies access to all chats.
3. At **Отправка** (write access), select a subset of those IDs for sending,
   editing, saving drafts and reacting. Press Enter to disable all changes.
   For a first test, consider allowing writes only in Saved Messages.
4. Review both lists. Type `да` (yes) to save your credentials, session and
   permissions in Keychain. Approve Keychain access only when you expect it.

Running `./setup.command` again replaces both lists. Restart your MCP client after
changing permissions. To sign out, stop the client and run
`.venv/bin/python -m tg_mcp logout`. Check **Settings → Devices** in Telegram
to verify that the Personal Telegram MCP session has ended.

## Connect an MCP client

### Codex CLI

From the repository root, run

```sh
codex mcp add personal-telegram -- "$PWD/scripts/serve"
```

Restart Codex. Ask it to list the available chats and review the list before
reading messages. To remove the registration, run `codex mcp remove personal-telegram`.
Your Telegram session stays active until you sign out.

### Other stdio clients

Use the absolute path to `scripts/serve`. For clients that support `mcpServers`,
replace the sample path in this configuration.

```json
{
  "mcpServers": {
    "personal-telegram": {
      "command": "/absolute/path/to/telegram-mcp/scripts/serve",
      "args": []
    }
  }
}
```

Enable client-side confirmation for all eight write tools as well.
Run only one server process per Telegram session at a time.

**Upgrading** — Run `uv sync --locked` and restart your client. Read access includes
draft text, documents and photos. Write access covers all eight actions below.
To narrow existing permissions, run `./setup.command` before restarting.

## Tools

### Read messages and media

| Tool | What it returns |
| --- | --- |
| `list_chats` | Allowed chats, unread counts and permission to request changes |
| `get_chat` | Title, type, description, username, forum and content protection flags, and member count when available |
| `get_messages` | Up to 30 messages, newest first. Pass `before_id` for older messages |
| `search_messages` | Text matches in one chat |
| `search_global` | Up to 30 recent matches across allowed chats, with chat IDs |
| `list_messages` | Messages between inclusive UTC dates `from_date` and `to_date` in `YYYY-MM-DD` format. Optionally filter by `search_query` or `topic_id` |
| `get_unread_messages` | Pages of unread incoming messages without marking them as read |
| `get_message_context` | A message and up to 10 surrounding messages on either side |
| `get_pinned_messages` | Pinned messages in one chat |
| `get_post_comments` | Comments on a channel post. Both the channel and the discussion group require read access |
| `get_message_link` | A link to a channel or supergroup message |
| `list_topics` | Forum topics, unread counts and pagination parameters in `next` |
| `get_drafts` | Draft text from allowed chats, optionally limited to one `chat_id` |
| `open_photo` | A JPEG preview up to 2048 pixels on the longest side. Accepts static JPEG, PNG and WebP images up to 25 megapixels |
| `inspect_document` | UTF-8 text, UTF-16 text with a byte order mark, a static image or text from one PDF page without OCR |
| `transcribe_media` | Transcript, language and duration of a voice note, audio file, video or round video message |
| `view_video` | 1–8 timestamped JPEG frames, 5 by default |

**Unread messages** — By default, `get_unread_messages` checks the latest 15 messages.
To read all pages, set `with_cursor=true` and pass each `next_before_id` as
`before_id` until the cursor is `null`. Continue even if `messages` is empty.
A page can contain only outgoing messages. Reading the chat elsewhere can change
the remaining results because the server checks read status on each page.

**Documents and photos** — Both `open_photo` and `inspect_document` accept files up
to 20 MiB. PDF page numbers start at 1. After 24,000 characters, pass `next_offset`
as `offset` on the same `page` to continue. Password-protected PDFs are unsupported.
Scans without a text layer may return empty text.

### Make changes with approval on your Mac

| Tool | Action |
| --- | --- |
| `request_send_message` | Send one plain-text message |
| `reply_to_message` | Reply to a specific `message_id` |
| `save_draft` | Replace the current Telegram draft with new text |
| `edit_message` | Replace the text or caption of your own message |
| `send_reaction` | Replace your reactions on a message with one standard Telegram emoji |
| `forward_message` | Send an approved copy of the text from `from_chat_id` to `to_chat_id` under your name, without a forward header, formatting or attachments |
| `send_file` | Choose a file up to 100 MiB in the macOS picker, then review its path, size, recipient and caption. Set `as_photo=true` for JPEG or PNG photos |
| `send_scheduled_message` | Schedule a message using `schedule_at` with an ISO 8601 time and explicit time zone, such as `2030-05-08T14:00:00+03:00` |

Messages and captions are limited to 500 characters and 10 lines. The server
disables formatting and link previews.

**Scheduled messages** — Approve the message at least 30 seconds before its
scheduled time. Telegram handles delivery even if you stop the server or revoke
local access. To cancel, open scheduled messages in Telegram.

## Local media processing and privacy

Try asking your client to “Show the context of the latest voice note in Saved
Messages and transcribe it” or “Show six frames from the last video and summarize
what the speakers said.” Sampled frames can miss brief events.

The `setup-model` command downloads
[MLX Whisper Large v3 Turbo](https://huggingface.co/mlx-community/whisper-large-v3-turbo)
to `~/Library/Caches/personal-telegram-mcp`. The weights take 1.61 GB.
The installer pins the revision and verifies the SHA-256 hashes of both files.
Run it again if you clear the cache.

Each transcription loads the model in a separate process. PyAV decodes audio and
video without a system FFmpeg installation. Audio and video files can be up to
100 MiB. Transcription accepts up to 10 minutes of audio. For longer requests,
you may need to increase the tool timeout in your MCP client.

The server keeps attachments and transcripts in memory. **Your MCP client receives
the results.** A cloud client may send them to a model provider and retain them in
chat history. Grant access only to appropriate chats and review
[Telegram's content licensing terms](https://telegram.org/tos/content-licensing)
and the [security model in Russian](SECURITY.md).

## Development

```sh
uv sync --locked
scripts/install-gitleaks.sh
git config --local core.hooksPath .githooks
.venv/bin/ruff check tg_mcp tests
.venv/bin/ruff format --check tg_mcp tests
.venv/bin/pytest -q
```

The tests exercise MCP over stdio and generate sample images, PDFs, OGG audio
and MP4 video. They simulate Telegram and approval dialogs, so you can run them
without a Telegram account or Whisper weights.

For a manual check after signing in, use Saved Messages. Cancel the first send
and verify that no message appeared. Then make a separate request to send a test
message and verify the result in Telegram.

Before publishing, run `.venv/bin/gitleaks git --redact` to scan Git history.
The local hook checks staged changes. GitHub Actions runs tests and scans history.
Dependabot checks for updates weekly.

## License

The source code is licensed under [Apache-2.0](LICENSE). Dependencies and model
weights have their own terms.
