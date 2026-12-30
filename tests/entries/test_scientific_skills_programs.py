# tests/entries/test_scientific_skills_programs.py
# Purpose: Checks the programs the Scientific Skills pack's skills run beside Python (manifest
#   pack.platform_tools on Linux x86-64: GNU Octave, R, the sequence and sequencing programs,
#   LibreOffice, ImageMagick, FFmpeg, ExifTool, Pandoc, Kaleido's browser, Parallel's and Arbor's
#   command lines, MultiQC): each pinned by sha256 from where it is published, named for the host in
#   its brief, and, where it is installed, doing a small real piece of its skill's work in the real
#   jail with no network: a tree from sequences, RNA reads counted against a small genome, R objects
#   turned into .h5ad by the skill's own script, MAGeCK's PDF report, documents and pictures.
# Used by: pytest (scripts/run_tests.py collects it). The jailed ones are skipped where the pack is
#   not installed or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import re

import pytest

from harness.entries import install
from tests.entries.test_scientific_skills import _entry, _jailed_python, _ready

here = pytest.mark.skipif(not _ready() or install.platform_key() != "linux-x64",
                          reason="Scientific Skills is not installed here, no sandbox, or not "
                                 "Linux x86-64")

# What a probe in the jail begins with: run(), which runs one command line and keeps what it said.
START = '''
import json, os, random, subprocess, sys
from pathlib import Path
out = {}
def run(name, line, **env):
    r = subprocess.run(["bash", "-c", line], capture_output=True, text=True, timeout=900,
                       errors="replace", env={**os.environ, **env})
    out[name] = [r.returncode, (r.stdout + r.stderr)[-1500:]]
    return r.stdout
def made(*names):
    out["made"] = {n: Path(n).stat().st_size if Path(n).is_file() else 0 for n in names}
'''


# Runs probe ``code`` in the pack's host's jail. Returns: What it kept.
def _probe(tmp_path, code: str, ro: tuple = ()) -> dict:
    proc = _jailed_python(tmp_path, START + code + "\nprint(json.dumps(out))\n", ro=ro)
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    bad = {k: v for k, v in out.items() if isinstance(v, list) and len(v) == 2
           and isinstance(v[0], int) and isinstance(v[1], str) and v[0] != 0}
    assert not bad, bad
    assert all(out.get("made", {}).values()), out["made"]
    return out


def test_its_programs_are_pinned_and_named_to_its_host():
    e = _entry()
    m = e.manifest
    tools = m.pack.platform_tools["linux-x64"]
    brief = (e.adapter_dir / m.pack.brief).read_text(encoding="utf-8")
    for name in ("octave", "R", "Rscript", "mafft", "iqtree3", "FastTree", "trimal", "blastn",
                 "blastp", "blastx", "tblastn", "tblastx", "makeblastdb", "blastdbcmd", "fastqc",
                 "fastp", "trim_galore", "salmon", "STAR", "featureCounts", "samtools", "bedtools",
                 "dcm2niix", "magick", "soffice", "pandoc", "exiftool", "ffmpeg", "ffprobe",
                 "pdfinfo", "pdftotext", "rg", "multiqc", "parallel-cli", "arbor"):
        assert name in tools and f"`{name}" in brief, name
    # Each from its project's own releases or conda's channels, whole by its sum and size.
    for d in m.install.extra["linux-x64"]:
        assert re.fullmatch(r"[0-9a-f]{64}", d.sha256) and d.size and d.url.startswith("https://")
        if "conda.anaconda.org" in d.url:
            assert re.match(r"https://conda\.anaconda\.org/(conda-forge|bioconda)/(linux-64|noarch)/",
                            d.url), d.url
    # What finds its own folders by a variable is given it.
    env = m.pack.env_on("linux-x64")
    for name in ("MAFFT_BINARIES", "OCTAVE_HOME", "RHOME", "BROWSER_PATH", "MAGICK_CONFIGURE_PATH"):
        assert env[name].startswith("{install}/"), name
    # Python programs on every platform it has.
    for plat in m.platforms:
        assert {"multiqc", "parallel-cli", "arbor"} <= set(m.pack.platform_tools[plat]), plat


# MAGeCK starts its own two programs by name, which its host must find.
def test_mageck_finds_its_own_programs():
    m = _entry().manifest
    for plat in ("linux-x64", "linux-arm64"):
        for name in ("RRA", "mageckGSEA"):
            assert m.pack.platform_tools[plat][name] == f"envs/mageck/bin/{name}", plat


@here
def test_jailed_a_tree_and_a_search_are_made_from_sequences(tmp_path):
    e = _entry()
    skill = e.source_dir / "skills" / "phylogenetics"
    phylo = install.installed(e) / "envs" / "phylo" / "bin" / "python"
    out = _probe(tmp_path, f'''
random.seed(4)
base = [random.choice("ACGT") for _ in range(600)]
def kin(seq, n):
    seq = list(seq)
    for i in random.sample(range(len(seq)), n):
        seq[i] = random.choice("ACGT")
    return seq
a, b = kin(base, 60), kin(base, 60)
rows = {{"a1": kin(a, 12), "a2": kin(a, 12), "a3": kin(a, 12)[:-9], "b1": kin(b, 12), "b2": kin(b, 12),
        "b3": kin(b, 12)[6:]}}
Path("in.fasta").write_text("".join(f">{{k}}\\n{{''.join(v)}}\\n" for k, v in rows.items()))
run("mafft", "mafft --auto in.fasta > al.fasta")
run("trimal", "trimal -in al.fasta -out tr.fasta -automated1")
run("iqtree", "iqtree3 -s tr.fasta -m MFP -B 1000 -T 1 --prefix iq")
run("fasttree", "FastTree -nt -gtr tr.fasta > ft.nwk")
run("skill", "{phylo} {skill}/scripts/phylogenetic_analysis.py --help")
run("db", "makeblastdb -in in.fasta -dbtype nucl -parse_seqids -out db/seqs")
Path("q.fasta").write_text(">q\\n" + "".join(rows["b2"][100:300]) + "\\n")
out["hit"] = run("blastn", "blastn -query q.fasta -db db/seqs -outfmt '6 sseqid pident' -max_target_seqs 6")
run("blastdbcmd", "blastdbcmd -db db/seqs -entry a1")
Path("p.fasta").write_text(">p1\\nMKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALPDAQ\\n")
run("pdb", "makeblastdb -in p.fasta -dbtype prot -out db/prot")
out["phit"] = run("blastp", "blastp -query p.fasta -db db/prot -outfmt '6 sseqid pident'")
run("blastx", "blastx -query q.fasta -db db/prot -outfmt 6")
run("tblastn", "tblastn -query p.fasta -db db/seqs -outfmt 6")
run("tblastx", "tblastx -query q.fasta -db db/seqs -outfmt 6")
import re
def split(tree):
    t = re.sub(r"[:)][^,()]*", lambda m: m.group(0)[0] if m.group(0)[0] == ")" else "", tree)
    return t
out["trees"] = [split(Path(p).read_text()) for p in ("iq.treefile", "ft.nwk")]
made("iq.treefile", "ft.nwk", "tr.fasta")
''', ro=(skill,))
    assert out["hit"].split()[0] == "b2" and out["phit"].split() == ["p1", "100.000"], out
    # Both trees part the a's from the b's: one clade of three holds one kind alone.
    for tree in out["trees"]:
        clades = [set(re.findall(r"[ab]\d", c)) for c in _clades(tree)]
        assert {"a1", "a2", "a3"} in clades or {"b1", "b2", "b3"} in clades, tree


# Returns: The text of each pair of brackets in ``tree``.
def _clades(tree: str) -> list[str]:
    out, open_ = [], []
    for i, c in enumerate(tree):
        if c == "(":
            open_.append(i)
        elif c == ")":
            out.append(tree[open_.pop():i + 1])
    return out


@here
def test_jailed_rna_reads_become_a_counts_matrix(tmp_path):
    out = _probe(tmp_path, r'''
import gzip
random.seed(7)
genome = "".join(random.choice("ACGT") for _ in range(60000))
genes = {"g1": (2000, 4000), "g2": (12000, 14000), "g3": (30000, 32000)}
Path("genome.fa").write_text(">chr1\n" + "\n".join(genome[i:i+80] for i in range(0, len(genome), 80)) + "\n")
Path("genes.gtf").write_text("".join(
    f'chr1\tmade\t{kind}\t{a+1}\t{b}\t.\t+\t.\tgene_id "{g}"; transcript_id "{g}.t";\n'
    for g, (a, b) in genes.items() for kind in ("gene", "transcript", "exon")))
Path("tx.fa").write_text("".join(f">{g}.t\n{genome[a:b]}\n" for g, (a, b) in genes.items()))
flip = str.maketrans("ACGT", "TGCA")
with gzip.open("s_1.fastq.gz", "wt") as r1, gzip.open("s_2.fastq.gz", "wt") as r2:
    n = 0
    for g, many in (("g1", 600), ("g2", 200), ("g3", 100)):
        a, b = genes[g]
        for _ in range(many):
            at = random.randrange(a, b - 250); part = genome[at:at+250]; n += 1
            r1.write(f"@r{n}/1\n{part[:100]}\n+\n{'I'*100}\n")
            r2.write(f"@r{n}/2\n{part[-100:].translate(flip)[::-1]}\n+\n{'I'*100}\n")
run("fastqc", "mkdir qc && fastqc -o qc s_1.fastq.gz s_2.fastq.gz")
run("fastp", "fastp -i s_1.fastq.gz -I s_2.fastq.gz -o c_1.fq.gz -O c_2.fq.gz -j fastp.json -h fastp.html")
run("trim_galore", "trim_galore --paired -o trimmed s_1.fastq.gz s_2.fastq.gz")
run("salmon index", "salmon index -t tx.fa -i idx -k 31")
run("salmon", "salmon quant -i idx -l A -1 c_1.fq.gz -2 c_2.fq.gz -p 2 -o salmon")
run("STAR index", "mkdir star && STAR --runMode genomeGenerate --genomeDir star --genomeFastaFiles genome.fa"
    " --sjdbGTFfile genes.gtf --sjdbOverhang 99 --genomeSAindexNbases 7 --runThreadN 2")
run("STAR", "STAR --genomeDir star --readFilesIn c_1.fq.gz c_2.fq.gz --readFilesCommand zcat"
    " --outSAMtype BAM SortedByCoordinate --quantMode GeneCounts --outFileNamePrefix al_ --runThreadN 2")
run("samtools", "samtools index al_Aligned.sortedByCoord.out.bam && samtools flagstat al_Aligned.sortedByCoord.out.bam")
run("featureCounts", "featureCounts -p --countReadPairs -a genes.gtf -o fc.txt al_Aligned.sortedByCoord.out.bam")
Path("g.bed").write_text("".join(f"chr1\t{a}\t{b}\t{g}\n" for g, (a, b) in genes.items()))
out["bed"] = run("bedtools", "bedtools coverage -a g.bed -b al_Aligned.sortedByCoord.out.bam -counts")
run("multiqc", "multiqc . -o report")
run("subread", "subread-buildindex -o sub genome.fa && subread-align -t 0 -i sub -r c_1.fq.gz -R c_2.fq.gz -o sub.bam")
out["counts"] = {r.split("\t")[0]: int(r.split("\t")[-1]) for r in Path("fc.txt").read_text().splitlines()[2:]}
out["salmon counts"] = {r.split("\t")[0]: float(r.split("\t")[-1]) for r in Path("salmon/quant.sf").read_text().splitlines()[1:]}
out["star counts"] = {r.split("\t")[0]: int(r.split("\t")[1]) for r in Path("al_ReadsPerGene.out.tab").read_text().splitlines()[4:]}
made("qc/s_1_fastqc.html", "trimmed/s_1_val_1.fq.gz", "report/multiqc_report.html", "sub.bam")
out["seen"] = sorted({r.split("\t")[0].split("_")[0] for r in Path("report/multiqc_data/multiqc_sources.txt").read_text().splitlines()[1:]})
''')
    # Every read came from one of three genes: each program finds about as many for each.
    for kind in ("counts", "salmon counts", "star counts"):
        for gene, many in (("g1", 600), ("g2", 200), ("g3", 100)):
            got = out[kind].get(gene, out[kind].get(f"{gene}.t", 0))
            assert abs(got - many) <= many * 0.05, (kind, out[kind])
    assert {"FastQC", "fastp", "STAR", "Salmon", "featureCounts"} <= set(out["seen"]), out["seen"]


@here
def test_jailed_r_objects_become_h5ad_and_mageck_makes_its_pdf_report(tmp_path):
    e = _entry()
    source = (e.source_dir / "skills" / "scanpy" / "references" / "r_interop.md").read_text(
        encoding="utf-8")
    script = next(b for b in re.findall(r"```r\n(.*?)```", source, re.DOTALL) if "writeH5AD" in b)
    out = _probe(tmp_path, f'''
Path("convert.R").write_text({script!r})
Path("make.R").write_text("""
suppressMessages({{library(Seurat); library(SingleCellExperiment)}})
set.seed(1); m <- matrix(rpois(200*30, 2), 200, 30, dimnames=list(paste0("g",1:200), paste0("c",1:30)))
m <- as(m, "dgCMatrix"); saveRDS(CreateSeuratObject(m), "seurat.rds")
saveRDS(SingleCellExperiment(list(counts=m)), "sce.rds"); write.csv(as.matrix(m), "m.csv")
library(ggplot2); ggsave("p.png", qplot(1:9, 1:9)); ggsave("p.pdf", qplot(1:9, 1:9))
""")
run("make", "Rscript make.R")
run("seurat", "Rscript convert.R seurat.rds seurat.h5ad"); run("sce", "Rscript convert.R sce.rds sce.h5ad")
import anndata, numpy as np, pandas as pd
want = pd.read_csv("m.csv", index_col=0)
def same(name):
    a = anndata.read_h5ad(name)
    x = a.X.toarray() if hasattr(a.X, "toarray") else np.asarray(a.X)
    return list(a.var_names) == list(want.index) and bool((x.T == want.to_numpy()).all())
out["same"] = [same("seurat.h5ad"), same("sce.h5ad")]
random.seed(2)
rows = ["sgRNA\\tgene\\tT1\\tT2\\tC1\\tC2"]
for g in range(60):
    for i in range(4):
        base = random.randint(300, 600); k = 6 if g == 0 else 1
        rows.append("\\t".join(map(str, [f"s{{g}}_{{i}}", f"G{{g}}", base*k, base*k+9, base, base+7])))
Path("counts.txt").write_text("\\n".join(rows) + "\\n")
run("mageck", "{install.installed(e)}/envs/mageck/bin/mageck test -k counts.txt -t T1,T2 -c C1,C2 -n demo --pdf-report")
out["top"] = Path("demo.gene_summary.txt").read_text().splitlines()[1].split("\\t")[0]
made("p.png", "p.pdf", "demo.pdf", "demo_summary.pdf")
''')
    assert out["same"] == [True, True], out
    # (Its summary lists the genes by how far they were lost: the one that grew is at its end.)
    assert out["top"].startswith("G")


@here
def test_jailed_matlab_code_runs_in_octave_and_draws(tmp_path):
    out = _probe(tmp_path, r'''
Path("t.m").write_text("""
x = linspace(0, 2*pi, 50); f = figure("visible", "off"); plot(x, sin(x)); title("sine");
print(f, "out.png", "-dpng", "-r150"); print(f, "out.pdf", "-dpdf"); print(f, "out.svg", "-dsvg");
A = rand(60); assert(norm(A*inv(A) - eye(60)) < 1e-8); save("-v7", "a.mat", "A");
[t, y] = ode45(@(t, y) -y, [0 1], 1); printf("ode %.4f\\n", y(end));
imwrite(uint8(255*rand(20)), "i.png"); printf("img %d\\n", size(imread("i.png"))(1));
printf("fsolve %.4f\\n", fsolve(@(x) x^2 - 2, 1)); x = glpk([1;1], [1 2], 3, [0;0], [], "U", "CC", -1); printf("lp %g\\n", sum(x));
""")
out["said"] = run("octave", "octave --no-gui t.m")
from scipy.io import loadmat
out["mat"] = list(loadmat("a.mat")["A"].shape)
made("out.png", "out.pdf", "out.svg", "i.png")
''')
    assert {"ode 0.3679", "img 20", "fsolve 1.4142", "lp 3"} <= set(out["said"].splitlines()), out
    assert out["mat"] == [60, 60]


@here
def test_jailed_documents_pictures_and_command_lines_work(tmp_path):
    out = _probe(tmp_path, r'''
import plotly.graph_objects as go
Path("a.md").write_text("# Berries\n\nThe haskap is hardy.\n"); run("pandoc", "pandoc a.md -o a.docx && pandoc a.md --pdf-engine=pdflatex -o c.pdf")
run("soffice", "soffice --headless --convert-to pdf a.docx")
out["text"] = run("pdftotext", "pdftotext a.pdf -"); out["info"] = run("pdfinfo", "pdfinfo a.pdf")
run("pdffonts", "pdffonts a.pdf"); run("pdfimages", "pdfimages -list a.pdf")
fig = go.Figure(go.Scatter(y=[1, 3, 2])); fig.write_image("p.png"); fig.write_image("p.svg"); fig.write_image("p.pdf")
run("magick", "magick p.png -resize 50% -colorspace Gray q.jpg")
out["size"] = run("identify", "magick identify -format '%wx%h' q.jpg")
out["exif"] = run("exiftool", "exiftool -overwrite_original -Artist=Ann q.jpg && exiftool -s3 -Artist q.jpg")
run("ffmpeg", "ffmpeg -v error -f lavfi -i testsrc=duration=1:size=64x64:rate=10 -pix_fmt yuv420p v.mp4")
out["frames"] = run("ffprobe", "ffprobe -v error -count_frames -show_entries stream=nb_read_frames -of csv=p=0 v.mp4")
import numpy as np, pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, MRImageStorage, generate_uid
study, series = generate_uid(), generate_uid(); Path("dcm").mkdir()
for z in range(4):
    meta = FileMetaDataset(); meta.MediaStorageSOPClassUID = MRImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid(); meta.TransferSyntaxUID = ExplicitVRLittleEndian
    s = FileDataset(None, {}, file_meta=meta, preamble=b"\0" * 128)
    s.SOPClassUID, s.SOPInstanceUID = MRImageStorage, meta.MediaStorageSOPInstanceUID
    s.StudyInstanceUID, s.SeriesInstanceUID, s.FrameOfReferenceUID = study, series, study
    s.Modality, s.Manufacturer, s.PatientName, s.SeriesNumber, s.InstanceNumber = "MR", "SIEMENS", "x", 1, z + 1
    s.ImagePositionPatient, s.ImageOrientationPatient = [0, 0, 2.0 * z], [1, 0, 0, 0, 1, 0]
    s.PixelSpacing, s.SliceThickness, s.ProtocolName = [1, 1], 2, "t1"
    s.Rows = s.Columns = 16; s.SamplesPerPixel = 1; s.PhotometricInterpretation = "MONOCHROME2"
    s.BitsAllocated = s.BitsStored = 16; s.HighBit = 15; s.PixelRepresentation = 0
    s.PixelData = (np.arange(256, dtype="uint16") + z).tobytes(); s.save_as(f"dcm/{z}.dcm", enforce_file_format=True)
run("dcm2niix", "dcm2niix -z n -f brain -o . dcm")
import nibabel; out["brain"] = list(nibabel.load("brain.nii").shape)
out["found"] = run("rg", "rg -c Berries a.md")
run("parallel", "parallel-cli --help"); run("arbor", "arbor --help"); run("multiqc", "multiqc --version")
made("p.png", "p.svg", "p.pdf", "c.pdf", "brain.json")
''')
    assert "The haskap is hardy." in out["text"] and "Pages:           1" in out["info"], out
    assert out["size"] == "350x250" and out["exif"].strip().endswith("Ann"), out
    assert out["frames"].strip(",\n") == "10" and out["brain"] == [16, 16, 4], out
    assert out["found"].strip() == "1"
