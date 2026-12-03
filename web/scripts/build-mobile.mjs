// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

import { execSync } from "node:child_process";

const apiBase = process.env.NEXT_PUBLIC_API_BASE || "https://mara.infinitosoft.com";
const env = { ...process.env, NEXT_PUBLIC_API_BASE: apiBase };

console.log(`[mara-mobile] Compilando bundle estático Next.js (API: ${apiBase})...`);
execSync("npm run build", { stdio: "inherit", env });

console.log("[mara-mobile] Sincronizando ativos com Capacitor Android...");
execSync("npx cap sync android", { stdio: "inherit", env });
