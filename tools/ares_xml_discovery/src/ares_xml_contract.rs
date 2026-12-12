use flate2::read::GzDecoder;
use quick_xml::{events::{BytesStart, Event}, Reader};
use serde::Serialize;
use std::{collections::BTreeMap, env, error::Error, fs::File, io::{BufReader, BufWriter, Read, Write}, path::Path};
use tar::Archive;

#[derive(Default, Serialize)]
struct ZakladniUdaje {
    #[serde(skip_serializing_if = "Option::is_none")]
    rejstrik: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    ico: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    obchodni_firma: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pravni_forma: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    sidlo: Option<BTreeMap<String, String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    datum_zapisu: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    datum_vymazu: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    cinnosti: Option<Vec<BTreeMap<String, String>>>,
}

#[derive(Default)]
struct ElementAcc {
    sidlo: BTreeMap<String, String>,
    cinnosti: Vec<BTreeMap<String, String>>,
    cinnost: BTreeMap<String, String>,
}

fn local_name(bytes: &[u8]) -> String {
    let name = String::from_utf8_lossy(bytes);
    name.rsplit(':').next().unwrap_or(&name).to_owned()
}

fn attr_text(event: &BytesStart<'_>, wanted: &str) -> Option<String> {
    event.attributes().flatten().find_map(|a| {
        if local_name(a.key.as_ref()) == wanted {
            a.unescape_value().ok().map(|v| v.into_owned())
        } else {
            None
        }
    })
}

fn text_of<R: Read>(reader: &mut Reader<BufReader<R>>, buffer: &mut Vec<u8>) -> Result<String, Box<dyn Error>> {
    let mut out = String::new();
    loop {
        match reader.read_event_into(buffer)? {
            Event::Text(t) => out.push_str(&t.unescape()?.into_owned()),
            Event::CData(t) => out.push_str(&String::from_utf8_lossy(&t).into_owned()),
            Event::End(_) => break,
            Event::Eof => return Err("unexpected EOF inside element".into()),
            _ => {}
        }
        buffer.clear();
    }
    Ok(out.trim().to_owned())
}

fn safe_member_path(path: &Path) -> bool {
    !path.is_absolute() && path.components().all(|c| {
        !matches!(c, std::path::Component::ParentDir | std::path::Component::Prefix(_))
    })
}

fn extract_xml<R: Read>(input: R) -> Result<Option<ZakladniUdaje>, Box<dyn Error>> {
    let mut reader = Reader::from_reader(BufReader::new(input));
    reader.config_mut().trim_text(true);
    let mut buffer = Vec::new();
    let mut result = ZakladniUdaje::default();
    let mut acc = ElementAcc::default();
    let mut stack: Vec<String> = Vec::new();
    let mut in_zakladni = false;
    let mut in_sidlo = false;
    let mut in_cinnost = false;

    loop {
        match reader.read_event_into(&mut buffer)? {
            Event::Start(event) => {
                let name = local_name(event.name().as_ref());
                if name == "Zakladni_udaje" { in_zakladni = true; }
                if in_zakladni {
                    match name.as_str() {
                        "Sidlo" => in_sidlo = true,
                        "Cinnost" => { in_cinnost = true; acc.cinnost.clear(); }
                        _ => {}
                    }
                }
                let attribute = if in_sidlo || in_cinnost {
                    attr_text(&event, "value")
                } else {
                    None
                };
                let consumes_end = in_zakladni && matches!(name.as_str(),
                    "Rejstrik" | "ICO" | "Obchodni_firma" | "ObchodniFirma" | "Pravni_forma" |
                    "PravniForma" | "Datum_zapisu" | "DatumZapisu" | "Datum_vymazu" | "DatumVymazu");
                if in_zakladni {
                    match name.as_str() {
                        "Rejstrik" => result.rejstrik = Some(text_of(&mut reader, &mut buffer)?).filter(|v| !v.is_empty()),
                        "ICO" => result.ico = Some(text_of(&mut reader, &mut buffer)?).filter(|v| !v.is_empty()),
                        "Obchodni_firma" | "ObchodniFirma" => result.obchodni_firma = Some(text_of(&mut reader, &mut buffer)?).filter(|v| !v.is_empty()),
                        "Pravni_forma" | "PravniForma" => result.pravni_forma = Some(text_of(&mut reader, &mut buffer)?).filter(|v| !v.is_empty()),
                        "Datum_zapisu" | "DatumZapisu" => result.datum_zapisu = Some(text_of(&mut reader, &mut buffer)?).filter(|v| !v.is_empty()),
                        "Datum_vymazu" | "DatumVymazu" => result.datum_vymazu = Some(text_of(&mut reader, &mut buffer)?).filter(|v| !v.is_empty()),
                        _ => {}
                    }
                }
                if let Some(v) = attribute {
                    if in_sidlo { acc.sidlo.entry(name.clone()).or_insert(v); }
                    else if in_cinnost { acc.cinnost.entry(name.clone()).or_insert(v); }
                }
                if !consumes_end { stack.push(name); }
            }
            Event::Empty(event) => {
                let name = local_name(event.name().as_ref());
                if in_zakladni {
                    if let Some(v) = attr_text(&event, "value") {
                        if in_sidlo { acc.sidlo.insert(name.clone(), v.clone()); }
                        if in_cinnost { acc.cinnost.insert(name, v); }
                    }
                }
            }
            Event::Text(text) => {
                if let Some(parent) = stack.last() {
                    let value = text.unescape()?.trim().to_owned();
                    if !value.is_empty() {
                        if in_sidlo { acc.sidlo.insert(parent.clone(), value.clone()); }
                        if in_cinnost { acc.cinnost.insert(parent.clone(), value); }
                    }
                }
            }
            Event::End(event) => {
                let name = local_name(event.name().as_ref());
                match name.as_str() {
                    "Sidlo" => in_sidlo = false,
                    "Cinnost" => { in_cinnost = false; if !acc.cinnost.is_empty() { acc.cinnosti.push(std::mem::take(&mut acc.cinnost)); } }
                    "Zakladni_udaje" => in_zakladni = false,
                    _ => {}
                }
                stack.pop();
            }
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }

    if result.rejstrik.is_none() && result.ico.is_none() && result.obchodni_firma.is_none()
        && acc.sidlo.is_empty() && acc.cinnosti.is_empty() {
        return Ok(None);
    }
    if !acc.sidlo.is_empty() { result.sidlo = Some(acc.sidlo); }
    if !acc.cinnosti.is_empty() { result.cinnosti = Some(acc.cinnosti); }
    Ok(Some(result))
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = env::args().collect();
    if args.len() != 3 {
        eprintln!("Usage: ares-xml-contract <archive.tar.gz> <records.jsonl>");
        std::process::exit(2);
    }

    let decoder = GzDecoder::new(File::open(&args[1])?);
    let mut archive = Archive::new(decoder);
    let output = File::create(&args[2])?;
    let mut writer = BufWriter::new(output);
    let mut xml_files = 0u64;
    let mut records = 0u64;

    for item in archive.entries()? {
        let mut entry = item?;
        let path = entry.path()?.into_owned();
        if !safe_member_path(&path) { return Err(format!("Unsafe archive member path: {}", path.display()).into()); }
        if !entry.header().entry_type().is_file()
            || path.extension().and_then(|e| e.to_str()).map(|e| !e.eq_ignore_ascii_case("xml")).unwrap_or(true)
        { continue; }

        xml_files += 1;
        match extract_xml(&mut entry) {
            Ok(Some(record)) => {
                serde_json::to_writer(&mut writer, &record)?;
                writer.write_all(b"\n")?;
                records += 1;
            }
            Ok(None) => {}
            Err(error) => eprintln!("Could not parse {}: {error}", path.display()),
        }
    }

    writer.flush()?;
    if xml_files == 0 { return Err("Archive contained no regular .xml files".into()); }
    println!("Wrote {records} JSONL records from {xml_files} XML files to {}", args[2]);
    Ok(())
}
