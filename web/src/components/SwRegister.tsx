// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"use client";

import { Capacitor } from "@capacitor/core";
import { useEffect } from "react";

export function SwRegister() {
  useEffect(() => {
    // Em pacote nativo Capacitor (Android/iOS), os ativos já vivem localmente no APK/IPA
    if (typeof window === "undefined" || Capacitor.isNativePlatform()) {
      return;
    }
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {
        // Falha silenciosa em ambientes sem HTTPS (exceto localhost)
      });
    }
  }, []);
  return null;
}
