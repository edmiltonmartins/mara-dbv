-- Trechos usados na resposta avaliada: permite achar falhas de busca a partir de avaliações negativas.
-- Formato: [{"chunk_id": int|null, "manual": str, "pagina": int, "score": float|null}, ...]
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS trechos_json JSONB;
