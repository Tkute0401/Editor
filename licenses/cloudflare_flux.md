# Cloudflare Workers AI FLUX.1-schnell (`cloudflare_flux`)

- **Model Card URL:** https://huggingface.co/black-forest-labs/FLUX.1-schnell
- **Cloudflare Model Docs:** https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/
- **Pricing Docs URL:** https://developers.cloudflare.com/workers-ai/platform/pricing/
- **License Read On:** 2026-12-06
- **Mode / Cost:** `api` / `free_plan_10000_neurons_per_day`

## Permitted Use Summary
`@cf/black-forest-labs/flux-1-schnell` is open-weighted under **Apache-2.0** (verified via Hugging Face model card on 2026-12-06) with Cloudflare Zero Data Retention on the free Workers AI allocation (10,000 free neurons/day resetting at 00:00 UTC).

## Restrictions & Verify Per Client
- **Neuron tracking:** `4.80` neurons per `512x512` tile + `9.60` neurons per step (sized by larger dimension). Local hard cap `8,000` neurons/day for images; `<= 1,500` neurons/day separate cap for low-priority text/vision.
- **Free plan only:** Never enable Workers Paid; any billing error marks the model `paid_only`.
- **Mandatory motion gate:** Generated stills MUST pass `parallax_25d` (Depth Anything V2 SMALL ONNX + `>= 10%` camera move); flat pan stills (`<= 6%`) are rejected.
- **Prompt safety:** No text, no logos, no real people, no brand names, no close-up hands. Output tagged `ai_generated=true`.
- **verify per client:** Ensure `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` are configured in `.env` and disclose AI-generated imagery where client/platform policies require.
