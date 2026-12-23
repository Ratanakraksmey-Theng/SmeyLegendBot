# Gemi_AI Staging (AlertBot)

Standalone staging deployment of Gemi_AI. It does not import production Python modules and uses separate Telegram credentials, environment variables, and a separate SQLite database path.

## Render setup

Create a **new Web Service**. Do not change the existing production service.

- Repository: `Ratanakraksmey-Theng/SmeyLegendBot`
- Branch: `staging/alertbot-isolated`
- Root Directory: `Alert-bot`
- Runtime: Python
- Build Command: `pip install -r requirements.txt`
- Start Command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Health Check Path: `/health`

## Required staging environment variables

| Variable | Purpose |
|---|---|
| `STAGING_BOT_TOKEN` | Token from a separate Telegram staging bot |
| `STAGING_CHAT_ID` | Staging destination chat for schedule/reminder messages |
| `STAGING_OWNER_TELEGRAM_ID` | Telegram numeric user ID allowed to manage owner commands |
| `STAGING_GEMINI_API_KEY` | Gemini API key used by staging |

## Optional staging environment variables

| Variable | Default / purpose |
|---|---|
| `STAGING_GEMINI_MODEL` | `gemini-3.1-flash-lite` |
| `STAGING_DAILY_LIMIT` | `20` |
| `STAGING_ENABLE_SCHEDULE` | `false`; enable after testing |
| `STAGING_API_TRIGGER_TOKEN` | Enables authenticated manual trigger endpoints |
| `STAGING_PUBLIC_BASE_URL` | Public staging URL for generated app previews; Render's `RENDER_EXTERNAL_URL` is used if omitted |
| `STAGING_USAGE_DB_PATH` | `staging_usage_stats.db` |


## Website / interface generation

Users can ask the staging bot to create a website or interface in natural language, or use `/app <description>`.

1. The bot generates a self-contained HTML page with inline CSS and vanilla JavaScript.
2. It replies with a temporary preview link (about 2 hours).
3. The requester can inspect the interface in a browser.
4. The requester can tap **Get HTML source code** to receive the complete `generated-website.html` file in Telegram.

The preview and source are held in service memory and are cleared on restart or expiry. This first version creates frontend-only demos: real authentication, payments, APIs, and database features are not connected. Generated previews run with a restrictive Content Security Policy and cannot make network requests.

## Isolation rules

1. Never put the production Telegram bot token in this service.
2. Use a separate Telegram bot created for staging.
3. Use a staging chat ID, not a production notification group.
4. All application secrets are read from `STAGING_*` variables.
5. Usage statistics use a separate SQLite filename/path.
6. Deploy this folder as its own Render service; do not repoint or redeploy production.

The service uses Telegram polling, so do not run multiple replicas with the same staging bot token.


## Two project-generation modes

### Website Preview
Use /app <description> or ask for a normal website/interface. This creates a standalone HTML preview with inline CSS and vanilla JavaScript. It must not contain Vue/React/Angular template syntax. The HTML source can be downloaded from Telegram.

### Full-Stack Project
Use /fullstack <description> or clearly request a full-stack project. The default stack is Vue 3 + Vite, Node.js + Express, and MySQL. Gemi_AI generates a multi-file project manifest, validates file paths and size limits, and sends a ZIP containing source files, SQL schema, .env.example, and README setup instructions.

Generated full-stack code is delivered as source only. The staging service does not execute generated projects or connect them to a real database. Extract the ZIP, review the code, configure environment variables, and run it locally.


### Full-stack interface preview
When a full-stack project is generated, the bot also attempts to create a separate standalone HTML interface preview and sends its temporary HTTPS link before the ZIP. The preview uses sample data and does not run the generated Vue app, Express API, or MySQL database. If preview generation fails, the source ZIP is still delivered. Preview links expire after approximately two hours and are held in process memory, so a service restart can invalidate them.


### Design and generated image assets
The standalone website generator now uses a stronger brand-specific design brief and can replace up to four approved image markers with Gemini-generated image assets. The default image model is `gemini-3.1-flash-image`; set `STAGING_IMAGE_MODEL` to another image-capable Gemini model if needed. Image generation is best-effort: if the configured model is unavailable or the API key lacks access, the bot still delivers the HTML/ZIP without those generated assets. Generated image data is embedded into the temporary preview, which remains in memory and expires after about two hours.
