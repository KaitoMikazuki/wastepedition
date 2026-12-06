// map.js: renders the place list + Leaflet map from /api/locations
(function () {
  const cfg = window.WASTEPEDITION || {};
  const KATIPUNAN = [14.6390, 121.0750];

  const listEl = document.getElementById("shop-list");
  const msgEl = document.getElementById("geo-msg");
  const fOpen = document.getElementById("f-open");
  const fPartners = document.getElementById("f-partners");
  const fJunkshops = document.getElementById("f-junkshops");

  let shops = [];
  let userPos = null;
  let nearestId = null;
  let map = null;
  let userMarker = null;
  const markers = {};

  // ---------- Map setup (page still works as a list if Leaflet fails to load) ----------
  if (window.L) {
    map = L.map("map", { scrollWheelZoom: false }).setView(KATIPUNAN, 15);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: "&copy; OpenStreetMap contributors",
    }).addTo(map);
  } else {
    document.getElementById("map").innerHTML =
      '<p class="map-fallback">The map couldn\'t load. The list still works.</p>';
  }

  // ---------- Helpers ----------
  function distanceKm(a, b) {
    // Haversine formula
    const R = 6371;
    const toRad = (d) => (d * Math.PI) / 180;
    const dLat = toRad(b.lat - a.lat);
    const dLng = toRad(b.lng - a.lng);
    const h =
      Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLng / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  }

  function formatDistance(km) {
    return km < 1 ? Math.round(km * 1000) + " m away" : km.toFixed(1) + " km away";
  }

  function escapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[c]);
  }

  const KIND = {
    kiosk: { label: "Kiosk", color: "#8a6d00", fill: "#f6c945" },
    refill: { label: "Refill station", color: "#1c4f8a", fill: "#5aa9e6" },
    shop: { label: "Partner shop", color: "#3d5a1e", fill: "#8bbf4a" },
    junkshop: { label: "Junkshop", color: "#0d4f5c", fill: "#1f8a9e" },
  };
  const ORDER = { kiosk: 0, refill: 1, shop: 2, junkshop: 3 };

  function binText(s) {
    if (s.kind !== "kiosk") return "";
    return s.full ? "Bin full, not accepting bottles" : `Bin ${s.fill_pct}% full`;
  }

  function popupHtml(s) {
    const k = KIND[s.kind] || KIND.kiosk;
    let body = "";
    if (s.kind === "kiosk")
      body = `${escapeHtml(s.setting)} · ${escapeHtml(s.hours)}<br>${escapeHtml(s.address)}<br>${binText(s)}<br>
              <a href="${cfg.returnUrl}?kiosk=${s.id}">Return bottles here</a>`;
    else if (s.kind === "junkshop")
      body = `${escapeHtml(s.hours)}<br>${escapeHtml(s.description)}`;
    else body = `${escapeHtml(s.hours)}<br>${escapeHtml(s.description)}<br>
              <a href="${cfg.rewardsUrl}">See rewards</a>`;
    return `<strong>${escapeHtml(s.name)}</strong><br><span>${k.label}</span><br>${body}`;
  }

  function markerFor(s) {
    const k = KIND[s.kind] || KIND.kiosk;
    const isKiosk = s.kind === "kiosk";
    return L.circleMarker([s.lat, s.lng], {
      radius: isKiosk ? 12 : 7,
      color: k.color,
      weight: isKiosk ? 4 : 2,
      fillColor: k.fill,
      fillOpacity: isKiosk ? 1 : 0.8,
    }).bindPopup(popupHtml(s));
  }

  // ---------- Rendering ----------
  function visibleShops() {
    let out = shops.filter((s) => {
      if (fOpen.checked && !s.open_now) return false;
      if (!fPartners.checked && (s.kind === "refill" || s.kind === "shop")) return false;
      if (!fJunkshops.checked && s.kind === "junkshop") return false;
      return true;
    });
    // Kiosks first. Within a group, nearest first once we know where the user is.
    out = out.slice().sort((a, b) =>
      (ORDER[a.kind] - ORDER[b.kind]) || (userPos ? a._dist - b._dist : a.name.localeCompare(b.name)));
    return out;
  }

  function render() {
    const list = visibleShops();

    // markers
    if (map) {
      Object.values(markers).forEach((m) => m.remove());
      list.forEach((s) => {
        if (!markers[s.id]) markers[s.id] = markerFor(s);
        markers[s.id].addTo(map);
      });
    }

    // list
    if (!list.length) {
      listEl.innerHTML =
        '<li class="empty-small">Nothing matches these filters. Try turning one off.</li>';
      return;
    }

    listEl.innerHTML = list.map((s) => {
      const k = KIND[s.kind] || KIND.kiosk;
      const tags = [];
      if (s.kind === "kiosk" && s.setting) tags.push(`<span class="tag tag-kiosk">${escapeHtml(s.setting)}</span>`);
      else tags.push(`<span class="tag tag-kind tag-${s.kind}">${k.label}</span>`);
      tags.push(s.open_now
        ? '<span class="tag tag-open">Open now</span>'
        : '<span class="tag tag-closed">Closed</span>');
      if (s.full) tags.push('<span class="tag tag-closed">Bin full</span>');

      const detail = s.kind === "kiosk" ? s.description : s.description;
      return `
        <li class="shop shop-${s.kind} ${s.id === nearestId ? "is-nearest" : ""}">
          <button type="button" class="shop-btn" data-id="${s.id}">
            ${s.id === nearestId ? '<span class="nearest-flag">Nearest kiosk to you</span>' : ""}
            <span class="shop-name">${escapeHtml(s.name)}</span>
            <span class="shop-addr">${escapeHtml(s.address)}</span>
            <span class="shop-meta">
              <span>${escapeHtml(s.hours)}</span>
              ${s._dist != null ? `<span>${formatDistance(s._dist)}</span>` : ""}
              ${s.kind === "kiosk" && !s.full ? `<span>${binText(s)}</span>` : ""}
            </span>
            ${detail ? `<span class="shop-addr">${escapeHtml(detail)}</span>` : ""}
            <span class="shop-tags">${tags.join("")}</span>
            ${s.kind === "kiosk" && !s.full ? `<span class="fillbar" aria-hidden="true"><span style="width:${s.fill_pct}%"></span></span>` : ""}
          </button>
        </li>`;
    }).join("");
  }

  // ---------- Events ----------
  listEl.addEventListener("click", (e) => {
    const btn = e.target.closest(".shop-btn");
    if (!btn || !map) return;
    const s = shops.find((x) => String(x.id) === btn.dataset.id);
    if (!s) return;
    map.flyTo([s.lat, s.lng], 17, { duration: 0.6 });
    markers[s.id] && markers[s.id].openPopup();
  });

  [fOpen, fPartners, fJunkshops].forEach((el) => el.addEventListener("change", render));

  document.getElementById("find-nearest").addEventListener("click", () => {
    if (!navigator.geolocation) {
      msgEl.textContent = "Your browser can't share location. Use the list instead.";
      return;
    }
    msgEl.textContent = "Getting your location…";
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        userPos = { lat: pos.coords.latitude, lng: pos.coords.longitude };
        shops.forEach((s) => (s._dist = distanceKm(userPos, s)));

        const candidates = shops.filter((s) => s.kind === "kiosk" && !s.full);
        const nearest = candidates.sort((a, b) => a._dist - b._dist)[0];
        nearestId = nearest ? nearest.id : null;
        msgEl.textContent = nearest
          ? `${nearest.name} is ${formatDistance(nearest._dist).replace(" away", "")} from you.`
          : "No kiosks with space found.";

        render();

        if (map && nearest) {
          if (userMarker) userMarker.remove();
          userMarker = L.circleMarker([userPos.lat, userPos.lng], {
            radius: 7, color: "#fff", weight: 3, fillColor: "#d6336c", fillOpacity: 1,
          }).addTo(map).bindTooltip("You");
          map.fitBounds(L.latLngBounds([userPos.lat, userPos.lng], [nearest.lat, nearest.lng]).pad(0.4));
          markers[nearest.id] && markers[nearest.id].openPopup();
        }
      },
      () => {
        msgEl.textContent = "Location access was blocked. Allow it in your browser settings, or pick from the list.";
      },
      { enableHighAccuracy: true, timeout: 10000 }
    );
  });

  // ---------- Load data ----------
  fetch(cfg.apiUrl)
    .then((r) => {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    })
    .then((data) => {
      shops = data;
      render();
    })
    .catch(() => {
      listEl.innerHTML =
        '<li class="empty-small">Couldn\'t load places. Refresh the page to try again.</li>';
    });
})();
