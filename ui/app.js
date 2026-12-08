// Minimal status page until the full M1-8 UI. Polls the Core Service API.
"use strict";

async function api(path) {
  const res = await fetch(path, { headers: { "X-Toolbox-Request": "1" } });
  return res.json();
}

function show(id, value) {
  document.getElementById(id).textContent = JSON.stringify(value, null, 1);
}

async function refresh() {
  try {
    const state = await api("/api/state");
    document.getElementById("svc-state").textContent = "運作中";
    show("svc", state.result.service);
    show("captures", state.result.captures);
    const duts = await api("/api/duts");
    show("duts", duts.result);
  } catch (err) {
    document.getElementById("svc-state").textContent = "無法連線";
  }
}

refresh();
setInterval(refresh, 2000);
