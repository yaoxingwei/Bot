# Sales Bot — Company Documents

Place your company documents (PDFs, images, spreadsheets, etc.) in this directory.
The bot scans this folder and makes files available for sending to customers.

## Directory Structure

```
company_docs/
├── README.md               # This file
├── product_catalog.pdf      # Product catalog (auto-matched)
├── price_list.pdf           # Price list (auto-matched)
├── company_introduction.pdf # Company intro
├── certificates/            # Certificates folder
│   ├── ce_certificate.pdf
│   ├── iso_certification.pdf
│   └── fda_certificate.pdf
├── product_manuals/         # Product-specific docs
│   ├── dressing_guide.pdf
│   └── syringe_specs.pdf
└── templates/               # Response templates
    └── quotation_template.xlsx
```

## How It Works

1. Add files to this directory
2. The bot scans them on startup
3. When a customer asks for materials (e.g., "price list", "catalog"), the bot finds the matching file
4. Files are sent as WhatsApp documents

## Supported File Types

- PDF (.pdf) — Best for manuals, catalogs, certificates
- Images (.jpg, .png) — For product photos
- Office docs (.docx, .xlsx, .pptx)
- Text files (.txt, .md, .csv)

## File Matching

Files can be matched by:
- **Keyword matching**: When a customer says "price", any file with "price" in its name is considered
- **LLM routing** (enable in config.json with `llm_file_routing: true`): The AI decides which files to send
- **Explicit config**: Files listed in `config.json` under `"files"` have explicit IDs and captions

## Adding Files

1. Drop the file into the appropriate subdirectory
2. Optionally add it to `config.json` under `"files"` with a descriptive ID and caption
3. (Re)start the bot — files are auto-detected
