const STATION_KEY = "smart_recloser_station";
const SERVER_URL = location.protocol === "file:" ? "http://127.0.0.1:5000" : "";

function go(page) {
    window.location.href = SERVER_URL ? SERVER_URL + "/" + page : page;
}

function getStationId() {
    return localStorage.getItem(STATION_KEY) || "";
}

function setStationId(id) {
    if (id) localStorage.setItem(STATION_KEY, id);
    else localStorage.removeItem(STATION_KEY);
}

function apiFetch(url, options = {}) {
    options.headers = Object.assign({}, options.headers || {});
    const sid = getStationId();
    if (sid) options.headers["X-Station-Id"] = sid;
    const fullUrl = url.startsWith("http") || location.protocol !== "file:" ? url : SERVER_URL + url;
    return fetch(fullUrl, options);
}

async function populateStationSelect(selectEl, defaultType) {
    if (!selectEl) return;
    const res = await apiFetch("/stations");
    const d = await res.json();
    const stations = d.stations || [];
    selectEl.innerHTML = "";
    stations.forEach(st => {
        const o = document.createElement("option");
        o.value = st.station_id;
        o.textContent = st.station_id + " — " + st.label;
        o.dataset.type = st.station_type;
        selectEl.appendChild(o);
    });
    let current = getStationId();
    if (!current && defaultType) {
        const match = stations.find(s => s.station_type === defaultType && s.active);
        if (match) current = match.station_id;
    }
    if (current && [...selectEl.options].some(o => o.value === current)) {
        selectEl.value = current;
    } else if (selectEl.options.length) {
        selectEl.value = selectEl.options[0].value;
    }
    setStationId(selectEl.value);
}

async function initStationBar(selectId, defaultType, onChange) {
    const selectEl = document.getElementById(selectId);
    if (!selectEl) return;
    try {
        await populateStationSelect(selectEl, defaultType);
        selectEl.addEventListener("change", () => {
            setStationId(selectEl.value);
            if (typeof onChange === "function") onChange();
        });
    } catch (e) {
        console.warn("Stations indisponibles", e);
    }
}
