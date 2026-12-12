export function downloadText(name, text, type = "application/json") {
  const url = URL.createObjectURL(new Blob([text], { type })), link = document.createElement("a")
  try {
    link.href = url; link.download = name
    document.body.append(link); link.click()
  } finally { link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000) }
}
