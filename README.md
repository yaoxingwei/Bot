# Sales Bot

WhatsApp sales assistant with CRM, DeepSeek AI, and customer management.
Runs on the openclaw/wacli binary for WhatsApp transport.

## Project Structure

```
bot/
├── main.py                  # Bot entry point (polling loop)
├── wacli_client.py          # WhatsApp transport (wacli binary wrapper)
├── crm.py                   # CRM: customer stars, tags, history, compression
├── llm_client.py            # DeepSeek API client
├── company_docs.py          # Company documents manager
├── history_compressor.py    # Chat history → summary compression
├── report.py                # CSV/Markdown export
├── config.json              # Configuration
├── build_wacli.sh           # Build wacli from third_party source
├── third_party/
│   └── wacli/               # openclaw/wacli (git clone, build with build_wacli.sh)
│       └── dist/wacli       # Built binary
├── company_docs/            # Company documents (PDFs, images, etc.)
│   ├── certificates/
│   ├── product_manuals/
│   └── templates/
├── data/                    # CRM SQLite database
├── state/                   # Bot runtime state
└── exports/                 # Exported reports
```

## Setup

```bash
# 1. Clone wacli as third_party dependency
cd third_party
git clone https://github.com/openclaw/wacli.git

# 2. Build wacli (needs Go 1.21+)
cd ..
bash build_wacli.sh

# 3. Set DeepSeek API key
export DEEPSEEK_API_KEY=sk-your-key-here

# 4. Login to WhatsApp (shows QR code)
./third_party/wacli/dist/wacli auth

# 5. Run the bot
python3.11 main.py --config config.json
```

## Update wacli

```bash
cd third_party/wacli
git pull
cd ../..
bash build_wacli.sh
```

## Features

- **DeepSeek AI** replies via OpenAI-compatible API
- **CRM**: 1-5★ star rating, auto-tags, message/order tracking
- **Auto-greeting**: Contacts inactive >7 days get automated check-ins
- **History compression**: >4000 char conversations auto-summarized
- **Company documents**: Files in `company_docs/` sent on demand
- **Export**: CSV + Markdown customer reports
- **Control commands**: `/help`, `/status`, `/customers`, `/export`, `/star`, `/tag`, etc.

## Control Commands

Bot owners (configured in `config.json` → `owners`) can send these via WhatsApp:

| Command | Description |
|---------|-------------|
| `/help` | Show all commands |
| `/status` | Bot status, customer count, uptime |
| `/start` / `/stop` | Enable/disable auto-reply |
| `/customers` | Customer summary table |
| `/customer <query>` | Customer detail by name/phone/JID |
| `/report` | Generate Markdown + CSV exports |
| `/export` | Export all customer data |
| `/docs` | List company documents |
| `/compress` | Force history compression |
| `/star <jid> <1-5>` | Set customer star rating |
| `/tag <jid> add/remove <tag>` | Manage customer tags |
| `/note <jid> <text>` | Add note to customer |
| `/greet` | Reset stale-customer greeting state |

## One-shot Commands

```bash
# Export customers to CSV
python3.11 main.py --config config.json --export-csv ./exports

# Show customer detail
python3.11 main.py --config config.json --customer-detail 8613800138000@s.whatsapp.net

# Show summary table
python3.11 main.py --config config.json --summary

# Dry run (process without sending)
python3.11 main.py --config config.json --dry-run
```

## Configuration

Edit `config.json`:

- `wacli_bin`: Path to wacli binary (default: `third_party/wacli/dist/wacli`)
- `model.base_url`: DeepSeek API endpoint
- `model.model`: Model name (default: `deepseek-chat`)
- `model.api_key_env`: Environment variable for API key
- `max_history_chars`: Compression threshold (default: 4000)
- `greeting_inactive_days`: Stale customer threshold (default: 7)
- `owners`: Phone numbers/JIDs that can use control commands
- `files`: Company documents list for auto-send
