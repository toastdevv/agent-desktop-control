var MAX_RAW_BYTES = 4096

function neutralizeMarkup(value) {
  var clean = String(value === undefined || value === null ? "" : value)
    .replace(/[\u0000-\u001F\u007F]+/g, " ")
    .replace(/\s+/g, " ")
    .replace(/^\s+|\s+$/g, "")
  return clean.replace(/</g, "\u2039").replace(/>/g, "\u203A")
}

function sanitizePlain(value, maxLen) {
  var clean = neutralizeMarkup(value)
  if (maxLen > 0 && clean.length > maxLen) {
    return clean.slice(0, maxLen - 1) + "\u2026"
  }
  return clean
}

function urlToLocalPath(urlValue) {
  var str = String(urlValue === undefined || urlValue === null ? "" : urlValue)
  if (str.indexOf("file://") === 0) {
    return decodeURIComponent(str.slice(7))
  }
  return str
}

function parseStateOutput(raw) {
  var text = String(raw === undefined || raw === null ? "" : raw)
  var lines = text.split("\n")
  var lockFlag = lines.length > 0 ? lines[0].replace(/^\s+|\s+$/g, "") : "OK"
  var runtimeFlag = lines.length > 1 ? lines[1].replace(/^\s+|\s+$/g, "") : "READY"
  var jsonText = lines.slice(2).join("\n").replace(/^\s+|\s+$/g, "")

  var parsed = {}
  if (jsonText !== "" && jsonText.length <= MAX_RAW_BYTES) {
    try {
      var candidate = JSON.parse(jsonText)
      if (candidate && typeof candidate === "object" && !Array.isArray(candidate)) {
        parsed = candidate
      }
    } catch (e) {
      parsed = {}
    }
  }

  var nextState = "armed"
  if (lockFlag === "HALTED" || parsed.status === "halted") {
    nextState = "halted"
  } else if (parsed.status === "active") {
    nextState = "active"
  }

  return {
    agentState: nextState,
    runtimeReady: runtimeFlag !== "UNCONFIGURED",
    lastDetail: sanitizePlain(parsed.detail || "", 80),
    activeMonitor: sanitizePlain(parsed.monitor || "", 32)
  }
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    MAX_RAW_BYTES: MAX_RAW_BYTES,
    neutralizeMarkup: neutralizeMarkup,
    sanitizePlain: sanitizePlain,
    urlToLocalPath: urlToLocalPath,
    parseStateOutput: parseStateOutput
  }
}
