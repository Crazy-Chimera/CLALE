use flate2::read::GzDecoder;
use quick_xml::{events::Event, Reader};
use serde::Serialize;
use std::{collections::BTreeMap, env, error::Error, fs::File, io::{BufRead, BufReader, Read}, path::Path};
use tar::Archive;

#[derive(Default, Serialize)]
struct Report {
    archive: String,
    xml_files: u64,
    malformed_xml_files: u64,
    root_element_counts: BTreeMap<String, u64>,
    direct_child_element_counts: BTreeMap<String, u64>,
    sample_paths: Vec<String>,
}

fn local_name(bytes: &[u8]) -> String {
    let name = String::from_utf8_lossy(bytes);
    name.rsplit(':').next().unwrap_or(&name).to_owned()
}

fn safe_member_path(path: &Path) -> bool {
    !path.is_absolute()
        && path.components().all(|component| {
            !matches!(component, std::path::Component::ParentDir | std::path::Component::Prefix(_))
        })
}

fn inspect_xml<R: Read>(input: R) -> Result<(String, BTreeMap<String, u64>), Box<dyn Error>> {
    // tar::Entry implements Read, not BufRead; quick-xml's buffered reader needs this adapter.
    let mut reader = Reader::from_reader(BufReader::new(input));
    reader.config_mut().trim_text(true);
    let mut buffer = Vec::new();
    let mut depth = 0usize;
    let mut root = String::new();
    let mut children = BTreeMap::new();

    loop {
        match reader.read_event_into(&mut buffer)? {
            Event::Start(event) => {
                let name = local_name(event.name().as_ref());
                if depth == 0 {
                    root = name;
                } else if depth == 1 {
                    *children.entry(name).or_insert(0) += 1;
                }
                depth += 1;
            }
            Event::Empty(event) => {
                let name = local_name(event.name().as_ref());
                if depth == 0 {
                    root = name;
                } else if depth == 1 {
                    *children.entry(name).or_insert(0) += 1;
                }
            }
            Event::End(_) => depth = depth.saturating_sub(1),
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }

    if root.is_empty() {
        return Err("XML document has no root element".into());
    }
    Ok((root, children))
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = env::args().collect();
    if args.len() != 3 {
        eprintln!("Usage: ares-xml-discovery <archive.tar.gz> <report.json>");
        std::process::exit(2);
    }
    let archive_path = &args[1];
    let mut report = Report { archive: archive_path.clone(), ..Report::default() };
    let decoder = GzDecoder::new(File::open(archive_path)?);
    let mut archive = Archive::new(decoder);

    for item in archive.entries()? {
        let mut entry = item?;
        let path = entry.path()?.into_owned();
        if !safe_member_path(&path) {
            return Err(format!("Unsafe archive member path: {}", path.display()).into());
        }
        if !entry.header().entry_type().is_file()
            || path.extension().and_then(|ext| ext.to_str()).map(|ext| !ext.eq_ignore_ascii_case("xml")).unwrap_or(true)
        {
            continue;
        }

        report.xml_files += 1;
        if report.sample_paths.len() < 10 {
            report.sample_paths.push(path.to_string_lossy().into_owned());
        }
        match inspect_xml(&mut entry) {
            Ok((root, children)) => {
                *report.root_element_counts.entry(root).or_insert(0) += 1;
                for (name, count) in children {
                    *report.direct_child_element_counts.entry(name).or_insert(0) += count;
                }
            }
            Err(error) => {
                report.malformed_xml_files += 1;
                eprintln!("Could not parse {}: {error}", path.display());
            }
        }
    }

    if report.xml_files == 0 {
        return Err("Archive contained no regular .xml files".into());
    }
    let output = File::create(&args[2])?;
    serde_json::to_writer_pretty(output, &report)?;
    println!("Scanned {} XML files ({} malformed); wrote {}", report.xml_files, report.malformed_xml_files, args[2]);
    Ok(())
}
