"""
拼写检查和语法检测工具
类似于 Word 的拼写/语法校对功能
"""
import re
import threading
from pathlib import Path
import gzip
from spellchecker import SpellChecker
from app.paths import WHITELIST_FILE
from app.utils.article_constants import (
    ABBR_VOWEL_SOUND,
    WORDLIKE_ALL_CAPS,
    WORDLIKE_CAPS,
    is_vowel_sound as _is_vowel_sound,
)

# 初始化英文拼写检查器
spell = SpellChecker(language='en')

_JOINER_SMALL_WORDS = {
    'a', 'an', 'and', 'as', 'at', 'be', 'by', 'for', 'from', 'if', 'in', 'into',
    'is', 'it', 'of', 'on', 'or', 'out', 'than', 'that', 'the', 'to', 'up', 'with',
}

_PDF_TECH_FRAGMENTS = {
    'dnb', 'dna', 'rna', 'coli', 'well', 'plate', 'buffer', 'library', 'sample',
    'reagent', 'kit', 'seq', 'mgi', 'sscir', 'dsdna', 'oligreen', 'qubit', 'contents',
}

_PDF_SPELL_SKIP_WORDS = {
    'transcranial', 'anonymization', 'jpg', 'fps', 'snr', 'tib', 'vrms', 'ghz', 'tis', 'pag', 'mproper',
}

_PDF_FIXED_PHRASE_MISSPELLINGS = [
    (re.compile(r'\blees\s+than\b', re.IGNORECASE), 'less than'),
    (re.compile(r'\btyped\s+of\b', re.IGNORECASE), 'types of'),
    (re.compile(r'\bnucleus\s+acid\b', re.IGNORECASE), 'nucleic acid'),
    (re.compile(r'\bpower\s+suppy\b', re.IGNORECASE), 'power supply'),
    (re.compile(r'\bwaster\s+container\b', re.IGNORECASE), 'waste container'),
    (re.compile(r'\bMDA\s+T-Regent\b', re.IGNORECASE), 'MDA T-Reagent'),
    (re.compile(r'\bDisgestive\s+Buffer\b', re.IGNORECASE), 'Digestive Buffer'),
    (re.compile(r'\bto\s+return\s+to\s+teh\b', re.IGNORECASE), 'to return to the'),
    (re.compile(r'\binformations\b', re.IGNORECASE), 'information'),
    (re.compile(r'\bequipments\b', re.IGNORECASE), 'equipment'),
    (re.compile(r'\bdatas\b', re.IGNORECASE), 'data'),
    (re.compile(r'\bin\s+the\s+same\s+time\b', re.IGNORECASE), 'at the same time'),
]

DOMAIN_ABBREVIATIONS = {
    'audt', 'auth', 'alof', 'dtbk', 'emrg', 'didt', 'paut', 'plok', 'sgud', 'rdmp',
    'imt', 'mi', 'ti', 'prf', 'ri', 'pi', 'sd', 'roi', 'fov', 'tgc',
    'ac', 'fl', 'hc', 'bpd', 'thd', 'apad', 'aptd', 'ttd', 'fta',
    'lvids', 'lvid', 'ef', 'clv', 'cle', 'clt', 'ef6', 'ef6-clv', 'ef6-cle', 'ef6-clt',
    'mah', 'mwh', 'vdc', 'vac', 'https', 'http', 'tcp', 'kcp', 'bmu', 'fda', 'iec', 'emc', 'rf', 'alara',
    'jpg', 'fps', 'snr', 'tib', 'vrms', 'ghz', 'tis', 'pag',
}

# 技术文档常用术语白名单
TECH_TERMS_WHITELIST = {
    'DNA', 'RNA', 'PCR', 'ELISA', 'IVD', 'FDA', 'CE', 'ISO', 'IEC',
    'QC', 'QA', 'R&D', 'PDF', 'HTML', 'XML', 'API', 'GUI', 'CLI',
    'USB', 'HDMI', 'LED', 'LCD', 'OLED', 'UV', 'IR', 'RF', 'EM',
    'ATP', 'CT', 'MRI', 'PET', 'ICU', 'ED', 'Rx', 'OTC',
    'MGI', 'BGISEQ', 'DNBSEQ', 'DNB', 'cPAS', 'CoolMPS',
    'Ltd', 'Inc', 'Corp', 'Co', 'Mr', 'Mrs', 'Ms', 'Dr', 'Prof',
    'eg', 'ie', 'etc', 'et al', 'vs', 'approx',
    'figs', 'fig', 'no', 'Nos',
    'Wuhan', 'Beijing', 'Shanghai', 'Shenzhen', 'China',
    'min', 'hr', 'sec', 'hrs', 'mins', 'secs',
    'ml', 'ul', 'l', 'dl', 'mg', 'ug', 'kg', 'g',
    'mm', 'cm', 'nm', 'um', 'pm', 'km',
    'rpm', 'pH',
    'A', 'mA', 'uA', 'V', 'mV', 'W', 'mW', 'kW',
    'nt', 'bp', 'kb', 'Mb', 'Gb',
    'ID', 'IV', 'IM', 'IP', 'SC', 'PO', 'PRN', 'QD', 'BID', 'TID', 'QID',
    'IgG', 'IgM', 'IgA', 'IgE', 'IgD', 'IgY',
    'Ab', 'Abs', 'Ag', 'Ags', 'mAb', 'mAbs',
    'HPLC', 'GC', 'MS', 'LC-MS', 'GC-MS', 'NMR', 'UV-Vis',
    'EDTA', 'PBS', 'TBS', 'PBST', 'TBST', 'SSC', 'SSPE',
    'BSA', 'DMSO', 'DMF', 'THF', 'MeOH', 'EtOH', 'IPA',
    'SDS', 'PAGE', 'Western',
    'IHC', 'ICC', 'IF', 'FISH', 'ISH', 'ELISPOT',
    'FACS', 'FCM', 'HSC',
    'app', 'apps', 'etc',
    'barcode', 'thermo', 'onestep', 'dsdna', 'invitrogen', 'axygen', 'wfex',
    'MGISP', 'MGISP-960', 'MGISP-100', 'MGISP-NE32', 'MGISP-NE384', 'MGISP-NE384RS', 'MGISP-NEX',
    'MGISP-Smart', 'MGISTP-7000', 'MGICLab', 'MGICLab-FZ90', 'MGICLab-FZ150K',
    'MGISEQ', 'MGISEQ-200', 'MGISEQ-2000', 'DNBelab', 'DNBelab-D4RS', 'DIPSEQ', 'StereOmics', 'GenSIRO', 'DNBs', 'ssCir',
    'cDNA', 'gDNA', 'cfDNA', 'ctDNA', 'FFPE', 'WGS', 'WES', 'RNA-seq', 'ChIP-seq', 'ATAC-seq',
    'qPCR', 'dPCR', 'NGS', 'SBS', 'OliGreen', 'Quant-iT', 'RiboGreen', 'PicoGreen', 'Qubit',
    'App-D', 'OS-SB', 'OS-DB', 'OS-App', 'aliquoting', 'quantitation', 'quantification',
    'oligonucleotide', 'uncyclized', 'microplates', 'vortexing', 'pipetting', 'centrifuging',
    'hybridization', 'denaturation', 'annealing', 'elongation', 'amplicon', 'multiplexing',
    'barcoding', 'pooling', 'normalization', 'titration', 'supernatant', 'precipitate', 'elution',
    'lysis', 'aliquots', 'WDesigner', 'Consumables.sp960', 'sp960', 'BWA', 'GATK', 'SAMtools',
    'BLAST', 'Bowtie', 'STAR', 'HISAT2', 'SPAdes', 'SOAPdenovo', 'FastQC', 'MultiQC', 'Trimmomatic',
    'Cutadapt', 'Seurat', 'Scanpy', 'NCBI', 'EMBL', 'DDBJ', 'Ensembl', 'UCSC', 'RefSeq', 'dbSNP',
    'dbGaP', 'GEO', 'SRA', 'COSMIC', 'ClinVar', 'OMIM', 'UniProt', 'PDB', 'nM', 'μM', 'mM',
    'RUO', 'IVDR', 'RoHS', 'WEEE', 'FCL', 'workflow', 'desktop', 'login', 'logout', 'Hamilton',
    'NVIDIA', 'GPU', 'GPUs', 'CPU', 'CPUs', 'CUDA', 'FASTQ', 'FASTQs', 'BCL', 'BCLs', 'SATA', 'NVMe',
    'SSD', 'SSDs', 'RAID', 'LAN', 'VLAN', 'IPv4', 'IPv6', 'DHCP', 'DNS', 'NAS', 'SAN', 'PCIe',
    'αCube', 'AlphaCube', 'DataCenter', 'datacenter', 'BioOS', 'ZLIMS', 'zLIMS',
    'HamiLton', 'Eppendorf', 'Fisher', 'LABTECH', 'Fluostar', 'Omega', 'BL21', 'DH5α', 'Greiner',
    'Bio-One', 'ssDNA', 'Oligreen', 'g-force', 'in vitro', 'in vivo', 'in situ', 'ex vivo', 'de novo',
    'e.g', 'i.e', 'P.R', 'R.P', 'U.S.A', 'U.S', 'U.K',
    'Ltd.', 'Co.', 'Inc.', 'LLC.', 'LLP.', 'Corp.',
    'Mr.', 'Mrs.', 'Ms.', 'Dr.', 'Prof.',
    'DNBSEQ-T20×2RS', 'DNBSEQ-T20×2', 'DNBSEQ-T10×4', 'DNBSEQ-T7', 'DNBSEQ-G99', 'DNBSEQ-G400', 'DNBSEQ-E25',
    'MGISP-Smart 8', 'CycloneSEQ', 'MegaBOLT', 'ZBOLT', 'OmicsNest', 'AlphaTool', 'PrepALL', 'RCR', 'OneStep', 'High-throughput',
    'T20×2', 'T10×4', 'T7+', 'T1+', 'G99', 'G10-FR', 'G100-ER', 'G400-ER', 'E25',
    'STP-3000', 'STP-7000', 'STP-B1000', 'SP-NE32', 'SP-NE384', 'SP-NEX', 'SP-100', 'SP-960', 'SP-Smart 8',
    'D4', 'FLP-L', 'FLP-L50', 'AIO', 'αCube', 'ZLIMS', 'ZSM', 'CLab-LT', 'CLab-FZ', 'CLab-FZ系列',
    'CLab-LN55K', 'CLab-LN55K Pro', 'CLab-Capper', 'Bloomics', 'PSS-B-01', 'DNBelabC-TaiM4',
    'Run Wizard', 'Cell Ranger', 'fluorometer', 'luminescence', 'chemiluminescence', 'nucleotide',
    'nuclease', 'polymerase', 'ligase', 'vector', 'plasmid', 'genome', 'transcriptome', 'proteome',
    'metabolome', 'diploid', 'haploid', 'polyploid', 'transformation', 'transfection', 'transduction',
    'cloning', 'fluorescence', 'purification', 'centrifugation', 'electrophoresis', 'chromatography',
    'spectrophotometer', 'restriction', 'fragmentation', 'mutation', 'allele', 'genotype', 'phenotype',
    'haplotype', 'phylogenetic', 'homologous', 'orthologous', 'paralogous', 'heterologous', 'polymorphism',
    'BMG', 'coli', 'pre', 'tech', 'AXYGEN', 'Thermo Fisher Scientific',
    'metagenomics', 'thermocycler', 'thermocyclers', 'multiplexing', 'subtyping',
    'omics', 'genomics', 'proteomics', 'transcriptomics', 'metabolomics',
    'epigenomics', 'lipidomics', 'spatialomics', 'spatial',
    'circularization', 'adapter', 'ligation', 'elute', 'enhancer', 'vortexer',
    'vortex', 'vortexes', 'Agilent', 'ALPAQUA', 'Ambion', 'Axygen', 'Covaris',
    'DynaMag', 'PerkinElmer', 'Invitrogen', 'ThermoFisher', 'CompleteGenomics',
    'Illumina', 'NEB', 'Takara', 'Qiagen', 'thaliana', 'saliva', 'ssDNA',
    'TE Buffer', 'En-TE', 'En-Beads', 'Bioanalyzer', 'Quant-iT',
    'Tris', 'CSS', 'UDB', 'fmol', 'fragmentase', 'repurification',
    'demultiplexing', 'techsupport', 'sativa', 'barcodes', 'RXN', 'PF',
    'basecall', 'basecalling', 'basecaller', 'cycler', 'cyclers', 'functionalized',
    'Nextera', 'TruSeq', 'nanoball', 'nanoballs', 'MDA', 'MSP', 'ATCG', 'Qty',
    'Bio-Rad', 'usersupplied', 'nonfiltered', 'non-filtered', 'de-bore', 'wide-bore',
    'axonometric',
    'preconfigure', 'preconfigured', 'preconfiguring',
}

SPELLCHECK_WHITELIST = {
    'exact': {
        'hengyunshan', 'guanggu', 'qingdao', 'shandong',
        'hamilton', 'eppendorf', 'axygen', 'greiner',
        'dnbseq', 'mgisp', 'mgistp', 'dnv', 'app-d', 'stereomics', 'dipseq',
    'dnase', 'rnase', 'oligodt', 'qubit', 'pcr', 'hsc',
        'dhs', 'bio', 'one', 'mgi', 'sto', 'sscir', 'dsdna', 'pbmc', 'hcl', 'agarose',
        'buffer', 'greiner', 'hamilton', 'mgitech', 'life', 'science',
        'te', 'multi', 'truseq', 'usersupplied',
    },
    'prefix': {'os-', 'app-', 't20-', 'mgisp-', 'dnbseq-'},
    'pattern': [
        (r'^[A-Z]{1,3}-\d{3}-\d{6}-\d{2}$', '产品编号'),
        (r'^\d+\.\d+$', '版本号'),
        (r'^[A-Za-z]+-[A-Za-z]+-V\d+(?:\.\d+)*$', '软件版本型号'),
        (r'^[A-Z]{2,}\d*(?:-[A-Za-z0-9]+)+$', '产品型号'),
    ],
}

_DICTIONARY_DIR = Path(__file__).resolve().parents[1] / 'dictionary'
_RUNTIME_WHITELIST_TERMS = set()
_WHITELIST_LOCK = threading.RLock()
MAX_OCCURRENCES_PER_WORD = 20


def _load_dictionary_file(name):
    path = _DICTIONARY_DIR / name
    if not path.exists():
        return set()
    terms = set()
    for line in path.read_text(encoding='utf-8').splitlines():
        term = line.strip()
        if term and not term.startswith('#'):
            terms.add(term)
    return terms


def _iter_wordlist_lines(path):
    if path.suffix == '.gz':
        with gzip.open(path, 'rt', encoding='utf-8') as handle:
            yield from handle
        return
    with path.open(encoding='utf-8') as handle:
        yield from handle


_ENGLISH_EXTRA_CACHE = None


def _read_english_extra_words():
    global _ENGLISH_EXTRA_CACHE
    if _ENGLISH_EXTRA_CACHE is not None:
        return _ENGLISH_EXTRA_CACHE
    words = []
    for name in ('english_extra.txt.gz', 'english_extra.txt'):
        path = _DICTIONARY_DIR / name
        if not path.exists():
            continue
        for raw in _iter_wordlist_lines(path):
            term = raw.strip().lower()
            if not term or term.startswith('#') or not term.isalpha() or len(term) < 3:
                continue
            words.append(term)
        break
    _ENGLISH_EXTRA_CACHE = words
    return words


def _load_english_extra_into_dictionary(checker):
    extra = _read_english_extra_words()
    if extra:
        checker.word_frequency.load_words(extra)


def _purge_known_typos_from_dictionary(checker):
    common = globals().get('COMMON_MISSPELLINGS')
    forced = globals().get('FORCED_MISSPELLINGS')
    typos = set()
    if isinstance(common, dict):
        for wrong, correct in common.items():
            wrong_key = str(wrong).lower()
            correct_key = str(correct or '').lower()
            if wrong_key and wrong_key != correct_key:
                typos.add(wrong_key)
    if isinstance(forced, (set, frozenset, list, tuple)):
        typos.update(str(word).lower() for word in forced)
    present = [word for word in typos if word in checker]
    if present:
        checker.word_frequency.remove_words(present)


EXTERNAL_TECH_TERMS = _load_dictionary_file('technical_terms.txt')
EXTERNAL_TRADEMARKS = _load_dictionary_file('trademarks.txt')


def _load_whitelist_words_from_json():
    if not WHITELIST_FILE.exists():
        return set()
    try:
        import json

        data = json.loads(WHITELIST_FILE.read_text(encoding='utf-8'))
    except Exception:
        return set()

    terms = set()
    for items in (data or {}).values():
        for item in items or []:
            word = str(item.get('word') or '').strip()
            if word:
                terms.add(word)
    return terms


def _build_exact_whitelist_terms(runtime_terms=None):
    exact_terms = set()
    for term in TECH_TERMS_WHITELIST | EXTERNAL_TECH_TERMS | EXTERNAL_TRADEMARKS | set(runtime_terms or set()):
        token = str(term or '').strip()
        if token:
            exact_terms.add(token)
    return exact_terms


def _collect_dictionary_words(terms):
    words = set()
    for term in terms or set():
        for piece in re.findall(r"[A-Za-z]+", str(term)):
            if len(piece) >= 2:
                words.add(piece.lower())
    return words


_TECH_TERMS_EXACT = _build_exact_whitelist_terms(_load_whitelist_words_from_json())


def _load_whitelist_into_dictionary(terms=None, *, reset=False):
    global spell
    if reset:
        spell = SpellChecker(language='en')
        _load_english_extra_into_dictionary(spell)
    words = _collect_dictionary_words(terms if terms is not None else _TECH_TERMS_EXACT)
    if words:
        spell.word_frequency.load_words(sorted(words))
    _purge_known_typos_from_dictionary(spell)


_load_whitelist_into_dictionary(_TECH_TERMS_EXACT, reset=True)


def get_exact_whitelist_snapshot():
    with _WHITELIST_LOCK:
        return set(_TECH_TERMS_EXACT)


_OMICS_SUFFIX = "omics"


def _is_omics_family(token: str) -> bool:
    """组学词族：以 omics 结尾的专业术语一律豁免（proteomics / metabolomics ...）。

    要求长度大于裸词 omics 本身，避免把裸词边界也放进来。
    """
    lower = str(token or "").lower()
    return lower.endswith(_OMICS_SUFFIX) and len(lower) > len(_OMICS_SUFFIX)


def is_whitelisted(word: str) -> bool:
    candidate = str(word or '').strip()
    if _is_protected_technical_token(candidate):
        return True
    if candidate in SPELLCHECK_WHITELIST['exact']:
        return True
    for prefix in SPELLCHECK_WHITELIST['prefix']:
        if candidate.startswith(prefix):
            return True
    for pattern, _ in SPELLCHECK_WHITELIST['pattern']:
        if re.match(pattern, candidate):
            return True
    if _is_omics_family(candidate):
        return True
    return False


def _singular_candidates(token):
    """生成 token 的单数候选形式（用于白名单复数还原匹配）。"""
    lower = (token or '').lower()
    cands = []
    if lower.endswith('ies') and len(lower) > 3:
        cands.append(lower[:-3] + 'y')
    if (lower.endswith('ses') or lower.endswith('xes') or lower.endswith('zes')
            or lower.endswith('ches') or lower.endswith('shes')):
        cands.append(lower[:-2])
    if lower.endswith('s') and not lower.endswith('ss') and len(lower) > 1:
        cands.append(lower[:-1])
    return cands


def _is_protected_technical_token(word: str) -> bool:
    token = str(word or '').strip().strip('.,;:()[]{}"\'®™©')
    if not token:
        return False
    with _WHITELIST_LOCK:
        if token in _TECH_TERMS_EXACT:
            return True
        if token in _RUNTIME_WHITELIST_TERMS:
            return True
        # 术语只以单数收录时，其规则复数形式同样视为已保护
        for candidate in _singular_candidates(token):
            if candidate in _TECH_TERMS_EXACT:
                return True
    if re.fullmatch(r'\d+(?:\.\d+)?[xX]', token):
        return True
    if re.fullmatch(r'(?:step|table|figure)\s*\d+', token, re.IGNORECASE):
        return True
    if re.fullmatch(r'[A-Za-z]+(?:-[A-Za-z0-9]+)+', token):
        return True
    return False

# 常见拼写错误映射表
COMMON_MISSPELLINGS = {
    'accomodate': 'accommodate',
    'acheive': 'achieve',
    'acheived': 'achieved',
    'acheiving': 'achieving',
    'acquiantance': 'acquaintance',
    'advertisment': 'advertisement',
    'agressive': 'aggressive',
    'allready': 'already',
    'alot': 'a lot',
    'amature': 'amateur',
    'annonymous': 'anonymous',
    'apparant': 'apparent',
    'appearence': 'appearance',
    'articel': 'article',
    'begining': 'beginning',
    'beleive': 'believe',
    'beleived': 'believed',
    'beleiving': 'believing',
    'beter': 'better',
    'betwen': 'between',
    'bindind': 'binding',
    'buisness': 'business',
    'calender': 'calendar',
    'carefull': 'careful',
    'carreer': 'career',
    'calibratation': 'calibration',
    'certifice': 'certified',
    'charater': 'character',
    'charaters': 'characters',
    'consitent': 'consistent',
    'challange': 'challenge',
    'changable': 'changeable',
    'charecter': 'character',
    'cheif': 'chief',
    'collegue': 'colleague',
    'collegues': 'colleagues',
    'comming': 'coming',
    'commitee': 'committee',
    'comparsion': 'comparison',
    'compatable': 'compatible',
    'competance': 'competence',
    'competant': 'competent',
    'complet': 'complete',
    'completly': 'completely',
    'comprable': 'comparable',
    'conceed': 'concede',
    'concious': 'conscious',
    'condamned': 'condemned',
    'confortable': 'comfortable',
    'congradulate': 'congratulate',
    'congradulations': 'congratulations',
    'conscent': 'consent',
    'consious': 'conscious',
    'consistant': 'consistent',
    'constistant': 'consistent',
    'contempory': 'contemporary',
    'convinience': 'convenience',
    'corrct': 'correct',
    'corrrect': 'correct',
    'curiousity': 'curiosity',
    'decribe': 'describe',
    'decribed': 'described',
    'deteced': 'detected',
    'defination': 'definition',
    'desciption': 'description',
    'descripton': 'description',
    'desparatly': 'desperately',
    'dessigned': 'designed',
    'develope': 'develop',
    'developement': 'development',
    'diffrent': 'different',
    'dificult': 'difficult',
    'disapline': 'discipline',
    'dispair': 'despair',
    'dissappear': 'disappear',
    'dissapoint': 'disappoint',
    'dissappoint': 'disappoint',
    'distroy': 'destroy',
    'docuement': 'document',
    'documnet': 'document',
    'doesnt': "doesn't",
    'dont': "don't",
    'ealier': 'earlier',
    'easiliy': 'easily',
    'effecient': 'efficient',
    'efford': 'effort',
    'effords': 'efforts',
    'eleminated': 'eliminated',
    'eligable': 'eligible',
    'embarass': 'embarrass',
    'embarassment': 'embarrassment',
    'emergecy': 'emergency',
    'emphaised': 'emphasised',
    'emphsis': 'emphasis',
    'emploee': 'employee',
    'emploees': 'employees',
    'enchanced': 'enhanced',
    'endevor': 'endeavor',
    'enforceing': 'enforcing',
    'engagment': 'engagement',
    'engeneering': 'engineering',
    'enlargeing': 'enlarging',
    'enthusisatic': 'enthusiastic',
    'entitied': 'entitled',
    'enviroment': 'environment',
    'enviromental': 'environmental',
    'envirument': 'environment',
    'eposide': 'episode',
    'equipement': 'equipment',
    'equippment': 'equipment',
    'dispalyed': 'displayed',
    'mangement': 'management',
    'shoud': 'should',
    'suppy': 'supply',
    'equivelant': 'equivalent',
    'lees': 'less',
    'errar': 'error',
    'errosion': 'erosion',
    'esential': 'essential',
    'espeically': 'especially',
    'essense': 'essence',
    'essestial': 'essential',
    'establisment': 'establishment',
    'exagerrate': 'exaggerate',
    'exagerrated': 'exaggerated',
    'exampel': 'example',
    'excedded': 'exceeded',
    'excelent': 'excellent',
    'excellant': 'excellent',
    'excercise': 'exercise',
    'excted': 'excited',
    'exectued': 'executed',
    'exelent': 'excellent',
    'existance': 'existence',
    'exsist': 'exist',
    'experiance': 'experience',
    'experpience': 'experience',
    'expiriment': 'experiment',
    'explanent': 'explanation',
    'explict': 'explicit',
    'extrordinary': 'extraordinary',
    'faciliy': 'facility',
    'familliar': 'familiar',
    'familar': 'familiar',
    'famouse': 'famous',
    'feasable': 'feasible',
    'firey': 'fiery',
    'flourescent': 'fluorescent',
    'folowing': 'following',
    'forhead': 'forehead',
    'foriegn': 'foreign',
    'formallly': 'formally',
    'forword': 'foreword',
    'fourties': 'forties',
    'friendhsip': 'friendship',
    'fullfil': 'fulfil',
    'fundametal': 'fundamental',
    'fundamentaly': 'fundamentally',
    'furios': 'furious',
    'furneral': 'funeral',
    'furthermore': 'furthermore',
    'futre': 'future',
    'gaurd': 'guard',
    'gaurdian': 'guardian',
    'generly': 'generally',
    'gerenate': 'generate',
    'goverment': 'government',
    'governer': 'governor',
    'govermental': 'governmental',
    'gracefull': 'graceful',
    'gradualy': 'gradually',
    'grammer': 'grammar',
    'guage': 'gauge',
    'guidence': 'guidance',
    'hasnt': "hasn't",
    'hasppy': 'happy',
    'heathy': 'healthy',
    'heighth': 'height',
    'hellp': 'help',
    'helpfull': 'helpful',
    'hesistant': 'hesitant',
    'heterogenous': 'heterogeneous',
    'hisself': 'himself',
    'historicaly': 'historically',
    'hitories': 'histories',
    'hitory': 'history',
    'hospitable': 'hospitable',
    'hould': 'hold',
    'howver': 'however',
    'hppened': 'happened',
    'humour': 'humor',
    'hvae': 'have',
    'idealogy': 'ideology',
    'ideosyncratic': 'idiosyncratic',
    'ignorrant': 'ignorant',
    'imagenary': 'imaginary',
    'imagin': 'imagine',
    'immedietly': 'immediately',
    'immeditely': 'immediately',
    'impeach': 'impeach',
    'implementtation': 'implementation',
    'impliment': 'implement',
    'importent': 'important',
    'importnat': 'important',
    'impressario': 'impresario',
    'inadvertant': 'inadvertent',
    'inadvertantly': 'inadvertently',
    'incorportae': 'incorporate',
    'incorported': 'incorporated',
    'incredable': 'incredible',
    'indefinately': 'indefinitely',
    'indepedant': 'independent',
    'indipendent': 'independent',
    'indispensible': 'indispensable',
    'individial': 'individual',
    'inevitableble': 'inevitable',
    'influance': 'influence',
    'influencial': 'influential',
    'inhabitant': 'inhabitant',
    'inheritage': 'heritage',
    'innoculate': 'inoculate',
    'innoculation': 'inoculation',
    'insistant': 'insistent',
    'insitution': 'institution',
    'inspec': 'inspect',
    'inspiration': 'inspiration',
    'instalation': 'installation',
    'instade': 'instead',
    'insted': 'instead',
    'instiution': 'institution',
    'instument': 'instrument',
    'integraly': 'integrally',
    'intelegent': 'intelligent',
    'intelled': 'intelligent',
    'intellectural': 'intellectual',
    'interuption': 'interruption',
    'intresting': 'interesting',
    'intrepid': 'intrepid',
    'invasion': 'invasion',
    'inventer': 'inventor',
    'invertibrates': 'invertebrates',
    'irregardless': 'regardless',
    'irresistable': 'irresistible',
    'irritible': 'irritable',
    'isnt': "isn't",
    'jewelery': 'jewelry',
    'judgement': 'judgment',
    'juniour': 'junior',
    'justfiy': 'justify',
    'keeped': 'kept',
    'kindom': 'kingdom',
    'knwo': 'know',
    'leran': 'learn',
    'liason': 'liaison',
    'libary': 'library',
    'librarry': 'library',
    'licence': 'license',
    'liesure': 'leisure',
    'lifetstyle': 'lifestyle',
    'littel': 'little',
    'litteral': 'literal',
    'litterally': 'literally',
    'livley': 'lively',
    'lmits': 'limits',
    'lnguage': 'language',
    'longevity': 'longevity',
    'loose': 'lose',
    'loosing': 'losing',
    'losed': 'lost',
    'lovley': 'lovely',
    'luckly': 'luckily',
    'lugage': 'luggage',
    'magasine': 'magazine',
    'magin': 'magic',
    'magnificient': 'magnificent',
    'maintainance': 'maintenance',
    'maintanance': 'maintenance',
    'maintenence': 'maintenance',
    'maintina': 'maintain',
    'majorirty': 'majority',
    'malfunc': 'malfunction',
    'managable': 'manageable',
    'managment': 'management',
    'manoeuvre': 'maneuver',
    'manufature': 'manufacture',
    'manufatured': 'manufactured',
    'manufaturing': 'manufacturing',
    'mapp': 'map',
    'margine': 'margin',
    'marraige': 'marriage',
    'mispell': 'misspell',
    'mispelled': 'misspelled',
    'mispelling': 'misspelling',
    'occured': 'occurred',
    'ocurred': 'occurred',
    'misterious': 'mysterious',
    'mistery': 'mystery',
    'mistry': 'mystery',
    'mobbile': 'mobile',
    'moderm': 'modem',
    'modle': 'model',
    'moisture': 'moisture',
    'monastary': 'monastery',
    'monitary': 'monetary',
    'motto': 'motto',
    'mould': 'mold',
    'mouldy': 'moldy',
    'mous': 'mouse',
    'moustache': 'mustache',
    'mucus': 'mucus',
    'muder': 'murder',
    'multi_media': 'multimedia',
    'mulitple': 'multiple',
    'murmer': 'murmur',
    'mythus': 'myths',
    'naive': 'naive',
    'naively': 'naively',
    'Napolean': 'Napoleon',
    'natural': 'natural',
    'nature': 'nature',
    'naturual': 'natural',
    'neccessary': 'necessary',
    'necessery': 'necessary',
    'neice': 'niece',
    'neigbourhood': 'neighbourhood',
    'neigbour': 'neighbour',
    'nervious': 'nervous',
    'newpaper': 'newspaper',
    'niche': 'niche',
    'nieghbor': 'neighbor',
    'nieghbours': 'neighbours',
    'noc': 'know',
    'noice': 'noise',
    'noone': 'no one',
    'noticable': 'noticeable',
    'noticably': 'noticeably',
    'nucus': 'mucus',
    'nuisance': 'nuisance',
    'obdurite': 'obdurate',
    'obediant': 'obedient',
    'obfus': 'obfuscate',
    'obligated': 'obligated',
    'observe': 'observe',
    'obstacal': 'obstacle',
    'ocassion': 'occasion',
    'ocassionally': 'occasionally',
    'occassion': 'occasion',
    'occassional': 'occasional',
    'occationally': 'occasionally',
    'occurrance': 'occurrence',
    'occurrances': 'occurrences',
    'ocur': 'occur',
    'offical': 'official',
    'olv': 'love',
    'omage': 'homage',
    'omission': 'omission',
    'omitted': 'omitted',
    'onery': 'onery',
    'oportunity': 'opportunity',
    'oposite': 'opposite',
    'oppen': 'open',
    'opperate': 'operate',
    'oppertunity': 'opportunity',
    'optomism': 'optimism',
    'orded': 'ordered',
    'organ': 'organ',
    'organim': 'organism',
    'organiztion': 'organization',
    'orientate': 'orient',
    'originnate': 'originate',
    'orignal': 'original',
    'other': 'other',
    'others': 'others',
    'otherwise': 'otherwise',
    'ought': 'ought',
    'outragious': 'outrageous',
    'ovre': 'over',
    'owe': 'owe',
    'pade': 'trade',
    'palate': 'palate',
    'pamflet': 'pamphlet',
    'paralell': 'parallel',
    'paralelly': 'parallelly',
    'parallely': 'parallelly',
    'parametter': 'parameter',
    'paranoya': 'paranoia',
    'parel': 'parrel',
    'parentical': 'parenthetical',
    'parit': 'party',
    'parliment': 'parliament',
    'partice': 'participate',
    'partiction': 'partition',
    'past': 'past',
    'paste': 'paste',
    'patent': 'patent',
    'patience': 'patience',
    'peace': 'peace',
    'peculure': 'peculiar',
    'peice': 'piece',
    'pelvis': 'pelvis',
    'penatrate': 'penetrate',
    'peninsula': 'peninsula',
    'pensil': 'pencil',
    'percieve': 'perceive',
    'percept': 'percept',
    'perfect': 'perfect',
    'performace': 'performance',
    'perform': 'perform',
    'perfume': 'perfume',
    'perjorative': 'pejorative',
    'permanant': 'permanent',
    'permenant': 'permanent',
    'permission': 'permission',
    'permit': 'permit',
    'peronal': 'personal',
    'perphas': 'perhaps',
    'persistant': 'persistent',
    'personel': 'personnel',
    'perspective': 'perspective',
    'perspire': 'perspire',
    'petetion': 'petition',
    'pevent': 'prevent',
    'phase': 'phase',
    'phenomenon': 'phenomenon',
    'phone': 'phone',
    'phylosophical': 'philosophical',
    'pictue': 'picture',
    'piece': 'piece',
    'pilot': 'pilot',
    'pinacle': 'pinnacle',
    'plagarism': 'plagiarism',
    'plane': 'plane',
    'platfoms': 'platforms',
    'platue': 'plateau',
    'pleadge': 'pledge',
    'pleasent': 'pleasant',
    'pleause': 'please',
    'plese': 'please',
    'plublish': 'publish',
    'pluse': 'pulse',
    'poem': 'poem',
    'poer': 'power',
    'poin': 'point',
    'pointer': 'pointer',
    'poisin': 'poison',
    'polish': 'polish',
    'polite': 'polite',
    'politicle': 'political',
    'poll': 'poll',
    'polutant': 'pollutant',
    'polute': 'pollute',
    'poluted': 'polluted',
    'ponder': 'ponder',
    'poniticale': 'pontificate',
    'poore': 'poor',
    'populare': 'popular',
    'popular': 'popular',
    'populism': 'populism',
    'pore': 'pore',
    'porpuse': 'purpose',
    'port': 'port',
    'portal': 'portal',
    'portion': 'portion',
    'portugese': 'Portuguese',
    'posess': 'possess',
    'possess': 'possess',
    'possibility': 'possibility',
    'possible': 'possible',
    'possum': 'opossum',
    'pot': 'pot',
    'potential': 'potential',
    'potentially': 'potentially',
    'poular': 'popular',
    'poularity': 'popularity',
    'pour': 'pour',
    'poverty': 'poverty',
    'power': 'power',
    'powerful': 'powerful',
    'practical': 'practical',
    'practically': 'practically',
    'practise': 'practise',
    'prairy': 'prairie',
    'prarie': 'prairie',
    'prayer': 'prayer',
    'preceed': 'precede',
    'preceeds': 'precedes',
    'preciouse': 'precious',
    'precipice': 'precipice',
    'prectice': 'practice',
    'predic': 'predict',
    'predict': 'predict',
    'prejudice': 'prejudice',
    'predomantly': 'predominantly',
    'prefered': 'preferred',
    'prefering': 'preferring',
    'priviledge': 'privilege',
    'pregancy': 'pregnancy',
    'preganant': 'pregnant',
    'pregnant': 'pregnant',
    'preliminary': 'preliminary',
    'prelude': 'prelude',
    'premature': 'premature',
    'premier': 'premier',
    'premise': 'premise',
    'premium': 'premium',
    'prepair': 'prepare',
    'prepairing': 'preparing',
    'prepairation': 'preparation',
    'prepeare': 'prepare',
    'prepearing': 'preparing',
    'preponderance': 'preponderance',
    'prerogative': 'prerogative',
    'presance': 'presence',
    'prescibed': 'prescribed',
    'prescription': 'prescription',
    'presedence': 'precedence',
    'presense': 'presence',
    'presidetal': 'presidential',
    'press': 'press',
    'pressure': 'pressure',
    'prestigious': 'prestigious',
    'presumibly': 'presumably',
    'pretection': 'protection',
    'pretty': 'pretty',
    'prevelant': 'prevalent',
    'prevent': 'prevent',
    'prevention': 'prevention',
    'previious': 'previous',
    'previous': 'previous',
    'previously': 'previously',
    'prey': 'prey',
    'priesthood': 'priesthood',
    'primarily': 'primarily',
    'primary': 'primary',
    'prime': 'prime',
    'primitive': 'primitive',
    'principal': 'principal',
    'principle': 'principle',
    'priniciple': 'principle',
    'privledge': 'privilege',
    'prize': 'prize',
    'probalby': 'probably',
    'probaly': 'probably',
    'probbably': 'probably',
    'probems': 'problems',
    'problem': 'problem',
    'probley': 'probably',
    'proccess': 'process',
    'proceed': 'proceed',
    'proceeds': 'proceeds',
    'proces': 'process',
    'process': 'process',
    'processe': 'processed',
    'processor': 'processor',
    'proclame': 'proclaimed',
    'proclaming': 'proclaiming',
    'prodcut': 'product',
    'prodcution': 'production',
    'producing': 'producing',
    'product': 'product',
    'production': 'production',
    'productive': 'productive',
    'productivity': 'productivity',
    'profesion': 'professor',
    'profesional': 'professional',
    'professer': 'professor',
    'professor': 'professor',
    'proficience': 'proficiency',
    'proficient': 'proficient',
    'profile': 'profile',
    'profitable': 'profitable',
    'profound': 'profound',
    'profusely': 'profusely',
    'program': 'program',
    'programer': 'programmer',
    'programing': 'programming',
    'programme': 'program',
    'recieve': 'receive',
    'refered': 'referred',
    'refering': 'referring',
    'referrence': 'reference',
    'seperate': 'separate',
    'progres': 'progress',
    'progress': 'progress',
    'progresive': 'progressive',
    'prohabitive': 'prohibitive',
    'projcet': 'project',
    'prokect': 'project',
    'proliferate': 'proliferate',
    'proliforate': 'proliferate',
    'prolog': 'prologue',
    'prominant': 'prominent',
    'promiscuous': 'promiscuous',
    'promissing': 'promising',
    'promote': 'promote',
    'promotion': 'promotion',
    'prompt': 'prompt',
    'pronouce': 'pronounce',
    'pronouced': 'pronounced',
    'pronouncement': 'pronouncement',
    'proof': 'proof',
    'propel': 'propel',
    'propeled': 'propelled',
    'propeling': 'propelling',
    'propensity': 'propensity',
    'proper': 'proper',
    'properally': 'properly',
    'properly': 'properly',
    'propert': 'property',
    'property': 'property',
    'prophacy': 'prophecy',
    'proponent': 'proponent',
    'proportion': 'proportion',
    'proposal': 'proposal',
    'propose': 'propose',
    'proposed': 'proposed',
    'proposes': 'proposes',
    'proposing': 'proposing',
    'propotion': 'proportion',
    'propotional': 'proportional',
    'propper': 'proper',
    'propriatary': 'proprietary',
    'propriatery': 'proprietary',
    'proprietory': 'proprietary',
    'prosecute': 'prosecute',
    'prosecution': 'prosecution',
    'prosess': 'process',
    'prosessor': 'professor',
    'prosperous': 'prosperous',
    'protect': 'protect',
    'protection': 'protection',
    'protien': 'protein',
    'protest': 'protest',
    'protocal': 'protocol',
    'protocall': 'protocol',
    'protocals': 'protocols',
    'protoplasm': 'protoplasm',
    'prototyp': 'prototype',
    'prototype': 'prototype',
    'protude': 'protrude',
    'proud': 'proud',
    'prove': 'prove',
    'proven': 'proven',
    'provide': 'provide',
    'providence': 'Providence',
    'provider': 'provider',
    'province': 'province',
    'provison': 'provision',
    'provocative': 'provocative',
    'proximate': 'proximate',
    'prudish': 'prudish',
    'prull': 'pry',
    'prune': 'prune',
    'pry': 'pry',
    'pseudo': 'pseudo',
    'pseudonym': 'pseudonym',
    'public': 'public',
    'publically': 'publicly',
    'publicly': 'publicly',
    'puchasing': 'purchasing',
    'puerile': 'puerile',
    'pump': 'pump',
    'puncuation': 'punctuation',
    'punctual': 'punctual',
    'punctuate': 'punctuate',
    'punctuation': 'punctuation',
    'pupil': 'pupil',
    'puppet': 'puppet',
    'purchase': 'purchase',
    'purchasing': 'purchasing',
    'pure': 'pure',
    'purile': 'puerile',
    'purpose': 'purpose',
    'purposed': 'purposed',
    'purposly': 'purposely',
    'purpously': 'purposely',
    'pursue': 'pursue',
    'pursuade': 'persuade',
    'pursuing': 'pursuing',
    'purveyor': 'purveyor',
    'purview': 'purview',
    'puzzle': 'puzzle',
    'quota': 'quota',
    'radical': 'radical',
    'raffle': 'raffle',
    'raise': 'raise',
    'ramification': 'ramification',
    'random': 'random',
    'rarely': 'rarely',
    'rate': 'rate',
    'rather': 'rather',
    'ratify': 'ratify',
    'ration': 'ration',
    'rationel': 'rational',
    'ravel': 'ravel',
    'reach': 'reach',
    'reacct': 'react',
    'reasearch': 'research',
    'reasin': 'reason',
    'rebel': 'rebel',
    'rebuke': 'rebuke',
    'rebuttle': 'rebuttal',
    'recall': 'recall',
    'recant': 'recant',
    'recapitulate': 'recapitulate',
    'receive': 'receive',
    'received': 'received',
    'receiver': 'receiver',
    'receiving': 'receiving',
    'recent': 'recent',
    'recently': 'recently',
    'receptacle': 'receptacle',
    'reception': 'reception',
    'receptor': 'receptor',
    'recess': 'recess',
    'recession': 'recession',
    'recipe': 'recipe',
    'recipient': 'recipient',
    'reciprocal': 'reciprocal',
    'reciprocate': 'reciprocate',
    'recital': 'recital',
    'recite': 'recite',
    'reckon': 'reckon',
    'reckless': 'reckless',
    'reclaim': 'reclaim',
    'recluse': 'recluse',
    'recognise': 'recognize',
    'recognition': 'recognition',
    'recognize': 'recognize',
    'recognizeable': 'recognizable',
    'recoil': 'recoil',
    'recollect': 'recollect',
    'recollection': 'recollection',
    'recommend': 'recommend',
    'recommendation': 'recommendation',
    'reconcile': 'reconcile',
    'reconciliation': 'reconciliation',
    'record': 'record',
    'recorder': 'recorder',
    'recording': 'recording',
    'recount': 'recount',
    'recover': 'recover',
    'recovery': 'recovery',
    'recreate': 'recreate',
    'recruit': 'recruit',
    'recruitment': 'recruitment',
    'rectangle': 'rectangle',
    'rectangular': 'rectangular',
    'rectification': 'rectification',
    'rectify': 'rectify',
    'rectitude': 'rectitude',
    'rectum': 'rectum',
    'recur': 'recur',
    'recurrence': 'recurrence',
    'recurrent': 'recurrent',
    'recurring': 'recurring',
    'recycle': 'recycle',
    'red': 'red',
    'redesign': 'redesign',
    'redirect': 'redirect',
    'rediscover': 'rediscover',
    'redistribute': 'redistribute',
    'reduce': 'reduce',
    'reduced': 'reduced',
    'reduces': 'reduces',
    'reducing': 'reducing',
    'reduction': 'reduction',
    'redundancy': 'redundancy',
    'redundant': 'redundant',
    'refer': 'refer',
    'referee': 'referee',
    'reference': 'reference',
    'referral': 'referral',
    'referred': 'referred',
    'referring': 'referring',
    'referer': 'referrer',
    'refine': 'refine',
    'refined': 'refined',
    'reflection': 'reflection',
    'reform': 'reform',
    'reformation': 'reformation',
    'refract': 'refract',
    'refrain': 'refrain',
    'refresh': 'refresh',
    'refugee': 'refugee',
    'refund': 'refund',
    'refurbish': 'refurbish',
    'refusal': 'refusal',
    'refuse': 'refuse',
    'regain': 'regain',
    'regal': 'regal',
    'regard': 'regard',
    'regatta': 'regatta',
    'regency': 'regency',
    'regent': 'regent',
    'regime': 'regime',
    'regimen': 'regimen',
    'region': 'region',
    'regional': 'regional',
    'register': 'register',
    'registrar': 'registrar',
    'registration': 'registration',
    'registry': 'registry',
    'regret': 'regret',
    'regular': 'regular',
    'regularly': 'regularly',
    'regulate': 'regulate',
    'regulation': 'regulation',
    'regulatory': 'regulatory',
    'rehab': 'rehab',
    'rehabilitation': 'rehabilitation',
    'rehash': 'rehash',
    'rehearsal': 'rehearsal',
    'rehearse': 'rehearse',
    'reign': 'reign',
    'reimburse': 'reimburse',
    'reinstall': 'reinstall',
    'reinstate': 'reinstate',
    'reiterate': 'reiterate',
    'reject': 'reject',
    'rejection': 'rejection',
    'rejoice': 'rejoice',
    'relate': 'relate',
    'related': 'related',
    'relation': 'relation',
    'relationship': 'relationship',
    'relative': 'relative',
    'relatively': 'relatively',
    'relax': 'relax',
    'relay': 'relay',
    'release': 'release',
    'relegate': 'relegate',
    'relent': 'relent',
    'relentless': 'relentless',
    'relevant': 'relevant',
    'reliability': 'reliability',
    'reliable': 'reliable',
    'reliance': 'reliance',
    'reliant': 'reliant',
    'relief': 'relief',
    'relieve': 'relieve',
    'religion': 'religion',
    'religious': 'religious',
    'relocate': 'relocate',
    'reluctance': 'reluctance',
    'reluctant': 'reluctant',
    'rely': 'rely',
    'remain': 'remain',
    'remainder': 'remainder',
    'remaining': 'remaining',
    'remains': 'remains',
    'remark': 'remark',
    'remarkable': 'remarkable',
    'remedy': 'remedy',
    'remember': 'remember',
    'remembrance': 'remembrance',
    'remind': 'remind',
    'reminder': 'reminder',
    'remonstrate': 'remonstrate',
    'remorse': 'remorse',
    'remote': 'remote',
    'removal': 'removal',
    'remove': 'remove',
    'rename': 'rename',
    'render': 'render',
    'rendezvous': 'rendezvous',
    'renew': 'renew',
    'renewable': 'renewable',
    'renewal': 'renewal',
    'renounce': 'renounce',
    'renovate': 'renovate',
    'renovation': 'renovation',
    'renown': 'renown',
    'renowned': 'renowned',
    'rent': 'rent',
    'rental': 'rental',
    'reorganize': 'reorganize',
    'repair': 'repair',
    'repatriate': 'repatriate',
    'repay': 'repay',
    'repeal': 'repeal',
    'repeat': 'repeat',
    'repeatedly': 'repeatedly',
    'repel': 'repel',
    'repent': 'repent',
    'repetition': 'repetition',
    'replace': 'replace',
    'replacement': 'replacement',
    'replay': 'replay',
    'replenish': 'replenish',
    'reply': 'reply',
    'report': 'report',
    'reporter': 'reporter',
    'represent': 'represent',
    'representation': 'representation',
    'representative': 'representative',
    'repress': 'repress',
    'repression': 'repression',
    'repressive': 'repressive',
    'reprieve': 'reprieve',
    'reprisal': 'reprisal',
    'reproach': 'reproach',
    'reproduce': 'reproduce',
    'reproduction': 'reproduction',
    'reproductive': 'reproductive',
    'reproof': 'reproof',
    'reprove': 'reprove',
    'reptile': 'reptile',
    'republic': 'republic',
    'repudiate': 'repudiate',
    'repugnant': 'repugnant',
    'repulse': 'repulse',
    'repulsion': 'repulsion',
    'repulsive': 'repulsive',
    'reputation': 'reputation',
    'request': 'request',
    'requiem': 'requiem',
    'require': 'require',
    'required': 'required',
    'requirement': 'requirement',
    'requisite': 'requisite',
    'rescue': 'rescue',
    'research': 'research',
    'researcher': 'researcher',
    'resell': 'resell',
    'resemble': 'resemble',
    'resent': 'resent',
    'reservation': 'reservation',
    'reserve': 'reserve',
    'reserved': 'reserved',
    'reservoir': 'reservoir',
    'reset': 'reset',
    'reside': 'reside',
    'residence': 'residence',
    'resident': 'resident',
    'residential': 'residential',
    'residual': 'residual',
    'residue': 'residue',
    'resign': 'resign',
    'resignation': 'resignation',
    'resilience': 'resilience',
    'resilient': 'resilient',
    'resist': 'resist',
    'resistance': 'resistance',
    'resolution': 'resolution',
    'resolve': 'resolve',
    'resonance': 'resonance',
    'resort': 'resort',
    'resource': 'resource',
    'respect': 'respect',
    'respectable': 'respectable',
    'respectful': 'respectful',
    'respecting': 'respecting',
    'respective': 'respective',
    'respectively': 'respectively',
    'respond': 'respond',
    'respondent': 'respondent',
    'response': 'response',
    'responsibility': 'responsibility',
    'responsible': 'responsible',
    'responsive': 'responsive',
    'rest': 'rest',
    'restart': 'restart',
    'restate': 'restate',
    'restaurant': 'restaurant',
    'restitution': 'restitution',
    'restless': 'restless',
    'restoration': 'restoration',
    'restore': 'restore',
    'restrain': 'restrain',
    'restraint': 'restraint',
    'restrict': 'restrict',
    'restriction': 'restriction',
    'restructure': 'restructure',
    'result': 'result',
    'resultant': 'resultant',
    'resume': 'resume',
    'retail': 'retail',
    'retain': 'retain',
    'retake': 'retake',
    'retaliate': 'retaliate',
    'retaliation': 'retaliation',
    'retard': 'retard',
    'retention': 'retention',
    'reticent': 'reticent',
    'retire': 'retire',
    'retirement': 'retirement',
    'retort': 'retort',
    'retouch': 'retouch',
    'retrace': 'retrace',
    'retract': 'retract',
    'retreat': 'retreat',
    'retrench': 'retrench',
    'retribution': 'retribution',
    'retrieve': 'retrieve',
    'retroactive': 'retroactive',
    'retrograde': 'retrograde',
    'retrospective': 'retrospective',
    'return': 'return',
    'reveal': 'reveal',
    'revelation': 'revelation',
    'revenge': 'revenge',
    'revenue': 'revenue',
    'reverence': 'reverence',
    'reverent': 'reverent',
    'reverse': 'reverse',
    'reversible': 'reversible',
    'revert': 'revert',
    'review': 'review',
    'reviewer': 'reviewer',
    'revise': 'revise',
    'revision': 'revision',
    'revisit': 'revisit',
    'revival': 'revival',
    'revive': 'revive',
    'revoke': 'revoke',
    'revolt': 'revolt',
    'revolution': 'revolution',
    'revolutionary': 'revolutionary',
    'revolve': 'revolve',
    'reward': 'reward',
    'rhetoric': 'rhetoric',
    'rhetorical': 'rhetorical',
    'rhyme': 'rhyme',
    'rhythm': 'rhythm',
    'rid': 'rid',
    'riddle': 'riddle',
    'ride': 'ride',
    'rider': 'rider',
    'ridge': 'ridge',
    'ridicule': 'ridicule',
    'ridiculous': 'ridiculous',
    'right': 'right',
    'righteous': 'righteous',
    'rigid': 'rigid',
    'rigorous': 'rigorous',
    'rim': 'rim',
    'rind': 'rind',
    'ring': 'ring',
    'rinse': 'rinse',
    'riot': 'riot',
    'ripe': 'ripe',
    'ripple': 'ripple',
    'rise': 'rise',
    'risk': 'risk',
    'risky': 'risky',
    'rite': 'rite',
    'ritual': 'ritual',
    'rival': 'rival',
    'rivalry': 'rivalry',
    'river': 'river',
    'rivet': 'rivet',
    'road': 'road',
    'roam': 'roam',
    'roar': 'roar',
    'roast': 'roast',
    'rob': 'rob',
    'robbery': 'robbery',
    'robe': 'robe',
    'robot': 'robot',
    'robust': 'robust',
    'rock': 'rock',
    'rocket': 'rocket',
    'rod': 'rod',
    'rode': 'ride',
    'rodent': 'rodent',
    'role': 'role',
    'roll': 'roll',
    'roller': 'roller',
    'romance': 'romance',
    'romantic': 'romantic',
    'roof': 'roof',
    'room': 'room',
    'root': 'root',
    'rope': 'rope',
    'rose': 'rose',
    'rot': 'rot',
    'rotate': 'rotate',
    'rotor': 'rotor',
    'rotten': 'rotten',
    'rough': 'rough',
    'roughly': 'roughly',
    'round': 'round',
    'route': 'route',
    'routine': 'routine',
    'rove': 'rove',
    'row': 'row',
    'royal': 'royal',
    'royalty': 'royalty',
    'rub': 'rub',
    'rubber': 'rubber',
    'rubble': 'rubble',
    'ruby': 'ruby',
    'rude': 'rude',
    'ruffle': 'ruffle',
    'rugged': 'rugged',
    'ruin': 'ruin',
    'rule': 'rule',
    'ruler': 'ruler',
    'rumor': 'rumor',
    'run': 'run',
    'runway': 'runway',
    'rural': 'rural',
    'rush': 'rush',
    'rust': 'rust',
    'rustic': 'rustic',
    'sacrifice': 'sacrifice',
    'sacrilege': 'sacrilege',
    'safe': 'safe',
    'safeguard': 'safeguard',
    'safely': 'safely',
    'safety': 'safety',
    'sage': 'sage',
    'said': 'said',
    'sail': 'sail',
    'sailor': 'sailor',
    'saint': 'saint',
    'sake': 'sake',
    'salary': 'salary',
    'sale': 'sale',
    'salient': 'salient',
    'saliva': 'saliva',
    'salmon': 'salmon',
    'salon': 'salon',
    'salt': 'salt',
    'salty': 'salty',
    'salute': 'salute',
    'salvation': 'salvation',
    'same': 'same',
    'sample': 'sample',
    'sanction': 'sanction',
    'sanctuary': 'sanctuary',
    'sand': 'sand',
    'sandal': 'sandal',
    'sane': 'sane',
    'sang': 'sing',
    'sank': 'sink',
    'sarcasm': 'sarcasm',
    'sarcastic': 'sarcastic',
    'sat': 'sit',
    'satin': 'satin',
    'satire': 'satire',
    'satisfaction': 'satisfaction',
    'satisfy': 'satisfy',
    'saturate': 'saturate',
    'sauce': 'sauce',
    'saucer': 'saucer',
    'sauna': 'sauna',
    'savage': 'savage',
    'save': 'save',
    'saving': 'saving',
    'saw': 'see',
    'say': 'say',
    'scale': 'scale',
    'scan': 'scan',
    'scandal': 'scandal',
    'scarce': 'scarce',
    'scare': 'scare',
    'scared': 'scared',
    'scarf': 'scarf',
    'scary': 'scary',
    'scatter': 'scatter',
    'scenario': 'scenario',
    'scene': 'scene',
    'scenery': 'scenery',
    'scent': 'scent',
    'scheme': 'scheme',
    'scholar': 'scholar',
    'scholarship': 'scholarship',
    'school': 'school',
    'science': 'science',
    'scientific': 'scientific',
    'scientist': 'scientist',
    'scold': 'scold',
    'scoop': 'scoop',
    'scope': 'scope',
    'scorch': 'scorch',
    'score': 'score',
    'scorn': 'scorn',
    'scout': 'scout',
    'scowl': 'scowl',
    'scramble': 'scramble',
    'scrap': 'scrap',
    'scrape': 'scrape',
    'scratch': 'scratch',
    'scrawl': 'scrawl',
    'scream': 'scream',
    'screen': 'screen',
    'screw': 'screw',
    'script': 'script',
    'scroll': 'scroll',
    'scrub': 'scrub',
    'scum': 'scum',
    'sea': 'sea',
    'seal': 'seal',
    'seam': 'seam',
    'search': 'search',
    'season': 'season',
    'seat': 'seat',
    'second': 'second',
    'secondary': 'secondary',
    'secret': 'secret',
    'secretary': 'secretary',
    'section': 'section',
    'sector': 'sector',
    'secure': 'secure',
    'security': 'security',
    'sediment': 'sediment',
    'see': 'see',
    'seed': 'seed',
    'seek': 'seek',
    'seem': 'seem',
    'seen': 'see',
    'seep': 'seep',
    'segment': 'segment',
    'seize': 'seize',
    'seizure': 'seizure',
    'seldom': 'seldom',
    'select': 'select',
    'selection': 'selection',
    'selfish': 'selfish',
    'sell': 'sell',
    'seller': 'seller',
    'semi': 'semi',
    'senate': 'senate',
    'senator': 'senator',
    'send': 'send',
    'sender': 'sender',
    'senior': 'senior',
    'sense': 'sense',
    'sensible': 'sensible',
    'sensetivity': 'sensitivity',
    'sensitivty': 'sensitivity',
    'sensitive': 'sensitive',
    'sentence': 'sentence',
    'sentiment': 'sentiment',
    'separate': 'separate',
    'sequence': 'sequence',
    'serene': 'serene',
    'serial': 'serial',
    'series': 'series',
    'sermon': 'sermon',
    'serpent': 'serpent',
    'servant': 'servant',
    'serve': 'serve',
    'server': 'server',
    'service': 'service',
    'session': 'session',
    'set': 'set',
    'setting': 'setting',
    'settle': 'settle',
    'settlement': 'settlement',
    'severe': 'severe',
    'shackle': 'shackle',
    'shade': 'shade',
    'shadow': 'shadow',
    'shaft': 'shaft',
    'shake': 'shake',
    'shaken': 'shaken',
    'shaky': 'shaky',
    'shall': 'shall',
    'shallow': 'shallow',
    'shame': 'shame',
    'shape': 'shape',
    'share': 'share',
    'shark': 'shark',
    'sharp': 'sharp',
    'shatter': 'shatter',
    'shave': 'shave',
    'shed': 'shed',
    'sheer': 'sheer',
    'sheet': 'sheet',
    'shelf': 'shelf',
    'shell': 'shell',
    'shelter': 'shelter',
    'shift': 'shift',
    'shine': 'shine',
    'shiny': 'shiny',
    'ship': 'ship',
    'shipment': 'shipment',
    'shock': 'shock',
    'shoe': 'shoe',
    'shook': 'shake',
    'shoot': 'shoot',
    'shop': 'shop',
    'shore': 'shore',
    'short': 'short',
    'shortage': 'shortage',
    'shortly': 'shortly',
    'shot': 'shot',
    'should': 'should',
    'shoulder': 'shoulder',
    'shout': 'shout',
    'shove': 'shove',
    'shovel': 'shovel',
    'show': 'show',
    'shower': 'shower',
    'shrewd': 'shrewd',
    'shriek': 'shriek',
    'shrink': 'shrink',
    'shroud': 'shroud',
    'shrug': 'shrug',
    'shrunk': 'shrink',
    'shudder': 'shudder',
    'shuffle': 'shuffle',
    'shun': 'shun',
    'shut': 'shut',
    'shutter': 'shutter',
    'shuttle': 'shuttle',
    'sibling': 'sibling',
    'sick': 'sick',
    'side': 'side',
    'siege': 'siege',
    'sieve': 'sieve',
    'sigh': 'sigh',
    'sight': 'sight',
    'sign': 'sign',
    'signal': 'signal',
    'signature': 'signature',
    'significance': 'significance',
    'significant': 'significant',
    'silence': 'silence',
    'silent': 'silent',
    'silhouette': 'silhouette',
    'silk': 'silk',
    'silly': 'silly',
    'silver': 'silver',
    'similar': 'similar',
    'similarly': 'similarly',
    'simple': 'simple',
    'simplify': 'simplify',
    'simply': 'simply',
    'simulate': 'simulate',
    'simultaneous': 'simultaneous',
    'since': 'since',
    'sincere': 'sincere',
    'sinecure': 'sinecure',
    'sing': 'sing',
    'singe': 'singe',
    'singer': 'singer',
    'single': 'single',
    'sink': 'sink',
    'sinuous': 'sinuous',
    'sir': 'sir',
    'siren': 'siren',
    'sister': 'sister',
    'sit': 'sit',
    'site': 'site',
    'situation': 'situation',
    'six': 'six',
    'size': 'size',
    'skate': 'skate',
    'skeleton': 'skeleton',
    'sketch': 'sketch',
    'sketchy': 'sketchy',
    'skill': 'skill',
    'skilled': 'skilled',
    'skim': 'skim',
    'skin': 'skin',
    'skip': 'skip',
    'skirt': 'skirt',
    'skull': 'skull',
    'slab': 'slab',
    'slack': 'slack',
    'slam': 'slam',
    'slander': 'slander',
    'slang': 'slang',
    'slant': 'slant',
    'slap': 'slap',
    'slash': 'slash',
    'slate': 'slate',
    'slaughter': 'slaughter',
    'slave': 'slave',
    'slavery': 'slavery',
    'slay': 'slay',
    'sleazy': 'sleazy',
    'sleek': 'sleek',
    'sleep': 'sleep',
    'sleepy': 'sleepy',
    'sleeve': 'sleeve',
    'slender': 'slender',
    'slice': 'slice',
    'slick': 'slick',
    'slide': 'slide',
    'slight': 'slight',
    'slim': 'slim',
    'slime': 'slime',
    'slimy': 'slimy',
    'sling': 'sling',
    'slip': 'slip',
    'slit': 'slit',
    'sliver': 'sliver',
    'slogan': 'slogan',
    'slope': 'slope',
    'sloppy': 'sloppy',
    'slot': 'slot',
    'slow': 'slow',
    'slowly': 'slowly',
    'slug': 'slug',
    'slum': 'slum',
    'slump': 'slump',
    'slur': 'slur',
    'slush': 'slush',
    'sly': 'sly',
    'smack': 'smack',
    'small': 'small',
    'smart': 'smart',
    'smash': 'smash',
    'smear': 'smear',
    'smell': 'smell',
    'smile': 'smile',
    'smirk': 'smirk',
    'smith': 'smith',
    'smog': 'smog',
    'smoke': 'smoke',
    'smooth': 'smooth',
    'smother': 'smother',
    'smudge': 'smudge',
    'smuggle': 'smuggle',
    'snack': 'snack',
    'snag': 'snag',
    'snail': 'snail',
    'snake': 'snake',
    'snap': 'snap',
    'snare': 'snare',
    'snarl': 'snarl',
    'snatch': 'snatch',
    'sneak': 'sneak',
    'sneaky': 'sneaky',
    'sneer': 'sneer',
    'sneeze': 'sneeze',
    'snicker': 'snicker',
    'sniff': 'sniff',
    'snip': 'snip',
    'snipe': 'snipe',
    'sniper': 'sniper',
    'snob': 'snob',
    'snoop': 'snoop',
    'snooze': 'snooze',
    'snore': 'snore',
    'snort': 'snort',
    'snout': 'snout',
    'snow': 'snow',
    'snowy': 'snowy',
    'snub': 'snub',
    'snuff': 'snuff',
    'snug': 'snug',
    'so': 'so',
    'soak': 'soak',
    'soap': 'soap',
    'soar': 'soar',
    'sob': 'sob',
    'sober': 'sober',
    'soccer': 'soccer',
    'social': 'social',
    'society': 'society',
    'sock': 'sock',
    'socket': 'socket',
    'soda': 'soda',
    'sofa': 'sofa',
    'soft': 'soft',
    'soften': 'soften',
    'software': 'software',
    'soil': 'soil',
    'solar': 'solar',
    'sold': 'sell',
    'soldier': 'soldier',
    'sole': 'sole',
    'solely': 'solely',
    'solemn': 'solemn',
    'solid': 'solid',
    'solidarity': 'solidarity',
    'solitary': 'solitary',
    'solo': 'solo',
    'solution': 'solution',
    'solve': 'solve',
    'somber': 'somber',
    'some': 'some',
    'somebody': 'somebody',
    'somehow': 'somehow',
    'someone': 'someone',
    'something': 'something',
    'sometime': 'sometime',
    'somewhat': 'somewhat',
    'somewhere': 'somewhere',
    'son': 'son',
    'sonar': 'sonar',
    'song': 'song',
    'soon': 'soon',
    'soot': 'soot',
    'soothe': 'soothe',
    'sophisticated': 'sophisticated',
    'sore': 'sore',
    'sorrow': 'sorrow',
    'sorry': 'sorry',
    'sort': 'sort',
    'sought': 'seek',
    'soul': 'soul',
    'sound': 'sound',
    'soup': 'soup',
    'sour': 'sour',
    'source': 'source',
    'south': 'south',
    'southern': 'southern',
    'sovereign': 'sovereign',
    'soviet': 'Soviet',
    'sow': 'sow',
    'space': 'space',
    'spacious': 'spacious',
    'spade': 'spade',
    'span': 'span',
    'spare': 'spare',
    'spark': 'spark',
    'sparrow': 'sparrow',
    'sparse': 'sparse',
    'spasm': 'spasm',
    'spawn': 'spawn',
    'speak': 'speak',
    'speaker': 'speaker',
    'spear': 'spear',
    'special': 'special',
    'specialist': 'specialist',
    'specialize': 'specialize',
    'species': 'species',
    'specific': 'specific',
    'specification': 'specification',
    'specify': 'specify',
    'specimen': 'specimen',
    'spectacle': 'spectacle',
    'spectacular': 'spectacular',
    'spectator': 'spectator',
    'spectrum': 'spectrum',
    'speculation': 'speculation',
    'speech': 'speech',
    'speed': 'speed',
    'speedy': 'speedy',
    'spell': 'spell',
    'spelling': 'spelling',
    'tecnical': 'technical',
    'spend': 'spend',
    'spent': 'spend',
    'sphere': 'sphere',
    'spice': 'spice',
    'spicy': 'spicy',
    'spider': 'spider',
    'spike': 'spike',
    'spill': 'spill',
    'spin': 'spin',
    'spine': 'spine',
    'spiral': 'spiral',
    'spirit': 'spirit',
    'spiritual': 'spiritual',
    'spit': 'spit',
    'spite': 'spite',
    'splash': 'splash',
    'splendid': 'splendid',
    'splice': 'splice',
    'split': 'split',
    'spoil': 'spoil',
    'spoke': 'speak',
    'spoken': 'speak',
    'sponge': 'sponge',
    'sponsor': 'sponsor',
    'spontaneous': 'spontaneous',
    'spoon': 'spoon',
    'sport': 'sport',
    'spot': 'spot',
    'spotless': 'spotless',
    'spouse': 'spouse',
    'spout': 'spout',
    'sprawl': 'sprawl',
    'spray': 'spray',
    'spread': 'spread',
    'spring': 'spring',
    'sprint': 'sprint',
    'sprout': 'sprout',
    'spruce': 'spruce',
    'sprung': 'spring',
    'spud': 'spud',
    'spun': 'spin',
    'spur': 'spur',
    'spurious': 'spurious',
    'spurt': 'spurt',
    'spy': 'spy',
    'squad': 'squad',
    'square': 'square',
    'squash': 'squash',
    'squat': 'squat',
    'squeak': 'squeak',
    'squeaky': 'squeaky',
    'squeal': 'squeal',
    'squeeze': 'squeeze',
    'squid': 'squid',
    'stab': 'stab',
    'stability': 'stability',
    'stable': 'stable',
    'stack': 'stack',
    'staff': 'staff',
    'stage': 'stage',
    'stagger': 'stagger',
    'stagnant': 'stagnant',
    'stagnate': 'stagnate',
    'stain': 'stain',
    'stair': 'stair',
    'staircase': 'staircase',
    'stake': 'stake',
    'stale': 'stale',
    'stalk': 'stalk',
    'stall': 'stall',
    'stamp': 'stamp',
    'stance': 'stance',
    'stand': 'stand',
    'standard': 'standard',
    'standing': 'standing',
    'staple': 'staple',
    'star': 'star',
    'starch': 'starch',
    'stare': 'stare',
    'stark': 'stark',
    'start': 'start',
    'startle': 'startle',
    'starvation': 'starvation',
    'starve': 'starve',
    'state': 'state',
    'statement': 'statement',
    'station': 'station',
    'stationary': 'stationary',
    'stationery': 'stationery',
    'statistic': 'statistic',
    'statue': 'statue',
    'status': 'status',
    'statute': 'statute',
    'steady': 'steady',
    'steak': 'steak',
    'steal': 'steal',
    'stealth': 'stealth',
    'steam': 'steam',
    'steel': 'steel',
    'steep': 'steep',
    'steer': 'steer',
    'stem': 'stem',
    'step': 'step',
    'stew': 'stew',
    'steward': 'steward',
    'stick': 'stick',
    'sticky': 'sticky',
    'stiff': 'stiff',
    'stifle': 'stifle',
    'still': 'still',
    'sting': 'sting',
    'stingy': 'stingy',
    'stink': 'stink',
    'stir': 'stir',
    'stitch': 'stitch',
    'stock': 'stock',
    'stoke': 'stoke',
    'stole': 'steal',
    'stolen': 'steal',
    'stomp': 'stomp',
    'stone': 'stone',
    'stony': 'stony',
    'stood': 'stand',
    'stool': 'stool',
    'stoop': 'stoop',
    'stop': 'stop',
    'store': 'store',
    'storm': 'storm',
    'story': 'story',
    'stout': 'stout',
    'stove': 'stove',
    'straight': 'straight',
    'straighten': 'straighten',
    'strain': 'strain',
    'strand': 'strand',
    'strange': 'strange',
    'stranger': 'stranger',
    'strangle': 'strangle',
    'strap': 'strap',
    'strategy': 'strategy',
    'straw': 'straw',
    'stray': 'stray',
    'streak': 'streak',
    'stream': 'stream',
    'street': 'street',
    'strength': 'strength',
    'strengthen': 'strengthen',
    'stress': 'stress',
    'stretch': 'stretch',
    'strict': 'strict',
    'stride': 'stride',
    'strife': 'strife',
    'strike': 'strike',
    'striking': 'striking',
    'string': 'string',
    'strip': 'strip',
    'stripe': 'stripe',
    'strive': 'strive',
    'stroke': 'stroke',
    'stroll': 'stroll',
    'strong': 'strong',
    'strongly': 'strongly',
    'struck': 'strike',
    'structure': 'structure',
    'struggle': 'struggle',
    'strung': 'string',
    'strut': 'strut',
    'stub': 'stub',
    'stubborn': 'stubborn',
    'stuck': 'stick',
    'student': 'student',
    'studio': 'studio',
    'study': 'study',
    'stuff': 'stuff',
    'stumble': 'stumble',
    'stump': 'stump',
    'stun': 'stun',
    'stung': 'sting',
    'stunk': 'stink',
    'stunning': 'stunning',
    'stunt': 'stunt',
    'stupid': 'stupid',
    'sturdy': 'sturdy',
    'style': 'style',
    'subject': 'subject',
    'submit': 'submit',
    'subordinate': 'subordinate',
    'subscribe': 'subscribe',
    'subsequent': 'subsequent',
    'subside': 'subside',
    'substance': 'substance',
    'substantial': 'substantial',
    'substitute': 'substitute',
    'subtitle': 'subtitle',
    'subtle': 'subtle',
    'suburb': 'suburb',
    'succeed': 'succeed',
    'success': 'success',
    'successful': 'successful',
    'such': 'such',
    'suck': 'suck',
    'sudden': 'sudden',
    'suddenly': 'suddenly',
    'sue': 'sue',
    'suffer': 'suffer',
    'sufficient': 'sufficient',
    'sugar': 'sugar',
    'suggest': 'suggest',
    'suggestion': 'suggestion',
    'suicide': 'suicide',
    'suit': 'suit',
    'suitable': 'suitable',
    'suitcase': 'suitcase',
    'suite': 'suite',
    'suitor': 'suitor',
    'sulk': 'sulk',
    'sultan': 'Sultan',
    'sum': 'sum',
    'summary': 'summary',
    'summer': 'summer',
    'summit': 'summit',
    'summon': 'summon',
    'sun': 'sun',
    'sundae': 'sundae',
    'sunday': 'Sunday',
    'sung': 'sing',
    'sunk': 'sink',
    'sunlight': 'sunlight',
    'sunny': 'sunny',
    'super': 'super',
    'superb': 'superb',
    'superficial': 'superficial',
    'superfluous': 'superfluous',
    'superintendent': 'superintendent',
    'superior': 'superior',
    'supermarket': 'supermarket',
    'supernatural': 'supernatural',
    'supervise': 'supervise',
    'supper': 'supper',
    'supplement': 'supplement',
    'supply': 'supply',
    'support': 'support',
    'supporter': 'supporter',
    'suppose': 'suppose',
    'supposed': 'supposed',
    'suppress': 'suppress',
    'supreme': 'supreme',
    'sure': 'sure',
    'surely': 'surely',
    'surf': 'surf',
    'surface': 'surface',
    'surfeit': 'surfeit',
    'surge': 'surge',
    'surgeon': 'surgeon',
    'surgery': 'surgery',
    'surplus': 'surplus',
    'surprise': 'surprise',
    'surprised': 'surprised',
    'surprising': 'surprising',
    'surreal': 'surreal',
    'surrender': 'surrender',
    'surround': 'surround',
    'surrounding': 'surrounding',
    'survey': 'survey',
    'survival': 'survival',
    'survive': 'survive',
    'survivor': 'survivor',
    'suspect': 'suspect',
    'suspend': 'suspend',
    'suspense': 'suspense',
    'suspicion': 'suspicion',
    'suspicious': 'suspicious',
    'sustain': 'sustain',
    'swab': 'swab',
    'swam': 'swim',
    'swamp': 'swamp',
    'swan': 'swan',
    'swap': 'swap',
    'swarm': 'swarm',
    'swat': 'swat',
    'sway': 'sway',
    'swear': 'swear',
    'sweat': 'sweat',
    'sweater': 'sweater',
    'sweep': 'sweep',
    'sweet': 'sweet',
    'swell': 'swell',
    'swept': 'sweep',
    'swift': 'swift',
    'swim': 'swim',
    'swindle': 'swindle',
    'swine': 'swine',
    'swing': 'swing',
    'swipe': 'swipe',
    'swirl': 'swirl',
    'switch': 'switch',
    'swollen': 'swell',
    'swoon': 'swoon',
    'swoop': 'swoop',
    'sword': 'sword',
    'swore': 'swear',
    'sworn': 'swear',
    'swum': 'swim',
    'swung': 'swing',
    'syllable': 'syllable',
    'symbol': 'symbol',
    'symbolic': 'symbolic',
    'symmetry': 'symmetry',
    'sympathetic': 'sympathetic',
    'sympathy': 'sympathy',
    'symphony': 'symphony',
    'symptom': 'symptom',
    'syndrome': 'syndrome',
    'synonym': 'synonym',
    'syntax': 'syntax',
    'synthesis': 'synthesis',
    'system': 'system',
    'systematic': 'systematic',
    'table': 'table',
    'tablet': 'tablet',
    'taboo': 'taboo',
    'tacit': 'tacit',
    'tack': 'tack',
    'tackle': 'tackle',
    'tact': 'tact',
    'tactful': 'tactful',
    'tactic': 'tactic',
    'tactics': 'tactics',
    'tail': 'tail',
    'tailor': 'tailor',
    'taint': 'taint',
    'take': 'take',
    'taken': 'take',
    'tale': 'tale',
    'talent': 'talent',
    'talented': 'talented',
    'talk': 'talk',
    'tall': 'tall',
    'tally': 'tally',
    'tame': 'tame',
    'tamper': 'tamper',
    'tan': 'tan',
    'tang': 'tang',
    'tangible': 'tangible',
    'tangle': 'tangle',
    'tank': 'tank',
    'tanker': 'tanker',
    'tap': 'tap',
    'tape': 'tape',
    'target': 'target',
    'tariff': 'tariff',
    'tarnish': 'tarnish',
    'task': 'task',
    'taste': 'taste',
    'tasteless': 'tasteless',
    'tasty': 'tasty',
    'taught': 'teach',
    'taunt': 'taunt',
    'taut': 'taut',
    'tavern': 'tavern',
    'tax': 'tax',
    'taxi': 'taxi',
    'taxpayer': 'taxpayer',
    'tea': 'tea',
    'teach': 'teach',
    'teacher': 'teacher',
    'teaching': 'teaching',
    'team': 'team',
    'teammate': 'teammate',
    'teamwork': 'teamwork',
    'tear': 'tear',
    'tease': 'tease',
    'technical': 'technical',
    'technically': 'technically',
    'technique': 'technique',
    'technology': 'technology',
    'tedious': 'tedious',
    'teenage': 'teenage',
    'teenager': 'teenager',
    'teens': 'teens',
    'teeth': 'teeth',
    'telegram': 'telegram',
    'telephone': 'telephone',
    'television': 'television',
    'tell': 'tell',
    'temper': 'temper',
    'temperature': 'temperature',
    'temple': 'temple',
    'tempo': 'tempo',
    'temporal': 'temporal',
    'temporary': 'temporary',
    'tempt': 'tempt',
    'temptation': 'temptation',
    'ten': 'ten',
    'tenant': 'tenant',
    'tend': 'tend',
    'tendency': 'tendency',
    'tender': 'tender',
    'tennis': 'tennis',
    'tense': 'tense',
    'tension': 'tension',
    'tent': 'tent',
    'tentative': 'tentative',
    'tenth': 'tenth',
    'tenure': 'tenure',
    'term': 'term',
    'terminal': 'terminal',
    'terminate': 'terminate',
    'terrain': 'terrain',
    'terrible': 'terrible',
    'terrific': 'terrific',
    'territory': 'territory',
    'terror': 'terror',
    'test': 'test',
    'testify': 'testify',
    'testimony': 'testimony',
    'text': 'text',
    'textbook': 'textbook',
    'texture': 'texture',
    'than': 'than',
    'thank': 'thank',
    'thanksgiving': 'Thanksgiving',
    'that': 'that',
    'theater': 'theater',
    'theft': 'theft',
    'their': 'their',
    'theirs': 'theirs',
    'them': 'them',
    'theme': 'theme',
    'themselves': 'themselves',
    'then': 'then',
    'theorem': 'theorem',
    'theory': 'theory',
    'therapy': 'therapy',
    'there': 'there',
    'thereafter': 'thereafter',
    'therefore': 'therefore',
    'thermal': 'thermal',
    'thermometer': 'thermometer',
    'these': 'these',
    'thesis': 'thesis',
    'they': 'they',
    'thick': 'thick',
    'thicken': 'thicken',
    'thickness': 'thickness',
    'thief': 'thief',
    'thigh': 'thigh',
    'thin': 'thin',
    'thing': 'thing',
    'think': 'think',
    'third': 'third',
    'thirst': 'thirst',
    'thirsty': 'thirsty',
    'thirteen': 'thirteen',
    'thirty': 'thirty',
    'this': 'this',
    'thorn': 'thorn',
    'thorough': 'thorough',
    'those': 'those',
    'though': 'though',
    'thought': 'thought',
    'thousand': 'thousand',
    'thread': 'thread',
    'threat': 'threat',
    'threaten': 'threaten',
    'three': 'three',
    'threshold': 'threshold',
    'threw': 'throw',
    'thrift': 'thrift',
    'thrifty': 'thrifty',
    'thrill': 'thrill',
    'thriller': 'thriller',
    'thrive': 'thrive',
    'throat': 'throat',
    'throne': 'throne',
    'throng': 'throng',
    'through': 'through',
    'throughout': 'throughout',
    'throw': 'throw',
    'thrust': 'thrust',
    'thug': 'thug',
    'thumb': 'thumb',
    'thunder': 'thunder',
    'thus': 'thus',
    'thwart': 'thwart',
    'tick': 'tick',
    'ticket': 'ticket',
    'tickle': 'tickle',
    'tidal': 'tidal',
    'tide': 'tide',
    'tidy': 'tidy',
    'tie': 'tie',
    'tier': 'tier',
    'tiger': 'tiger',
    'tight': 'tight',
    'tile': 'tile',
    'till': 'till',
    'tilt': 'tilt',
    'timber': 'timber',
    'time': 'time',
    'timely': 'timely',
    'timer': 'timer',
    'timid': 'timid',
    'tin': 'tin',
    'tinge': 'tinge',
    'tingle': 'tingle',
    'tint': 'tint',
    'tiny': 'tiny',
    'tip': 'tip',
    'tire': 'tire',
    'tired': 'tired',
    'tissue': 'tissue',
    'title': 'title',
    'to': 'to',
    'toast': 'toast',
    'tobacco': 'tobacco',
    'today': 'today',
    'toddler': 'toddler',
    'toe': 'toe',
    'together': 'together',
    'toil': 'toil',
    'toilet': 'toilet',
    'token': 'token',
    'told': 'tell',
    'tolerance': 'tolerance',
    'tolerant': 'tolerant',
    'toll': 'toll',
    'tomato': 'tomato',
    'tomb': 'tomb',
    'tomorrow': 'tomorrow',
    'tone': 'tone',
    'tongue': 'tongue',
    'tonight': 'tonight',
    'tool': 'tool',
    'tooth': 'tooth',
    'top': 'top',
    'topic': 'topic',
    'torch': 'torch',
    'torment': 'torment',
    'torn': 'tear',
    'tornado': 'tornado',
    'torpedo': 'torpedo',
    'torrent': 'torrent',
    'torso': 'torso',
    'torture': 'torture',
    'toss': 'toss',
    'total': 'total',
    'totally': 'totally',
    'tote': 'tote',
    'touch': 'touch',
    'touching': 'touching',
    'tough': 'tough',
    'tour': 'tour',
    'tourist': 'tourist',
    'tournament': 'tournament',
    'tow': 'tow',
    'toward': 'toward',
    'towards': 'towards',
    'towel': 'towel',
    'tower': 'tower',
    'town': 'town',
    'toxic': 'toxic',
    'toxin': 'toxin',
    'trace': 'trace',
    'track': 'track',
    'tract': 'tract',
    'trade': 'trade',
    'trader': 'trader',
    'tradition': 'tradition',
    'traditional': 'traditional',
    'traffic': 'traffic',
    'tragedy': 'tragedy',
    'tragic': 'tragic',
    'trail': 'trail',
    'trailer': 'trailer',
    'train': 'train',
    'trainee': 'trainee',
    'trainer': 'trainer',
    'trait': 'trait',
    'traitor': 'traitor',
    'tramp': 'tramp',
    'transaction': 'transaction',
    'transcript': 'transcript',
    'transfer': 'transfer',
    'transform': 'transform',
    'transient': 'transient',
    'transistor': 'transistor',
    'transit': 'transit',
    'transition': 'transition',
    'translate': 'translate',
    'translation': 'translation',
    'transmission': 'transmission',
    'transmit': 'transmit',
    'transplant': 'transplant',
    'transport': 'transport',
    'trap': 'trap',
    'trash': 'trash',
    'travel': 'travel',
    'tray': 'tray',
    'treasure': 'treasure',
    'treasury': 'treasury',
    'treat': 'treat',
    'treaty': 'treaty',
    'tree': 'tree',
    'trek': 'trek',
    'tremble': 'tremble',
    'tremendous': 'tremendous',
    'trench': 'trench',
    'trend': 'trend',
    'trendy': 'trendy',
    'trial': 'trial',
    'triangle': 'triangle',
    'tribe': 'tribe',
    'tribute': 'tribute',
    'trick': 'trick',
    'tricky': 'tricky',
    'tried': 'try',
    'trifle': 'trifle',
    'trigger': 'trigger',
    'trillion': 'trillion',
    'trim': 'trim',
    'trio': 'trio',
    'trip': 'trip',
    'triple': 'triple',
    'triumph': 'triumph',
    'trivial': 'trivial',
    'trolley': 'trolley',
    'troop': 'troop',
    'trophy': 'trophy',
    'tropical': 'tropical',
    'trot': 'trot',
    'trouble': 'trouble',
    'troublesome': 'troublesome',
    'trout': 'trout',
    'truck': 'truck',
    'true': 'true',
    'truly': 'truly',
    'trumpet': 'trumpet',
    'trunk': 'trunk',
    'trust': 'trust',
    'truth': 'truth',
    'try': 'try',
    'tub': 'tub',
    'tube': 'tube',
    'tuck': 'tuck',
    'tuesday': 'Tuesday',
    'tug': 'tug',
    'tuition': 'tuition',
    'tumble': 'tumble',
    'tumor': 'tumor',
    'tuna': 'tuna',
    'tune': 'tune',
    'tunnel': 'tunnel',
    'turban': 'turban',
    'turf': 'turf',
    'turkey': 'turkey',
    'turn': 'turn',
    'turnip': 'turnip',
    'turret': 'turret',
    'turtle': 'turtle',
    'tutor': 'tutor',
    'tutorial': 'tutorial',
    'twelve': 'twelve',
    'twenty': 'twenty',
    'twice': 'twice',
    'twig': 'twig',
    'twilight': 'twilight',
    'twin': 'twin',
    'twine': 'twine',
    'twinkle': 'twinkle',
    'twist': 'twist',
    'twitch': 'twitch',
    'two': 'two',
    'type': 'type',
    'typical': 'typical',
    'typist': 'typist',
    'tyranny': 'tyranny',
    'tyrant': 'tyrant',
    'udder': 'udder',
    'ugly': 'ugly',
    'ulcer': 'ulcer',
    'ultimate': 'ultimate',
    'ultimately': 'ultimately',
    'umbrella': 'umbrella',
    'umpire': 'umpire',
    'unable': 'unable',
    'uncle': 'uncle',
    'under': 'under',
    'undergo': 'undergo',
    'undergraduate': 'undergraduate',
    'underground': 'underground',
    'underline': 'underline',
    'underlying': 'underlying',
    'undermine': 'undermine',
    'underneath': 'underneath',
    'understand': 'understand',
    'understanding': 'understanding',
    'undertake': 'undertake',
    'undo': 'undo',
    'undone': 'undo',
    'undoubtedly': 'undoubtedly',
    'unemployed': 'unemployed',
    'unemployment': 'unemployment',
    'unexpected': 'unexpected',
    'unfair': 'unfair',
    'unfold': 'unfold',
    'unfortunate': 'unfortunate',
    'unfortunately': 'unfortunately',
    'unhappy': 'unhappy',
    'unhealthy': 'unhealthy',
    'uniform': 'uniform',
    'union': 'union',
    'unique': 'unique',
    'unit': 'unit',
    'unite': 'unite',
    'united': 'united',
    'unity': 'unity',
    'universal': 'universal',
    'universe': 'universe',
    'university': 'university',
    'unknown': 'unknown',
    'unless': 'unless',
    'unlike': 'unlike',
    'unlikely': 'unlikely',
    'unload': 'unload',
    'unlock': 'unlock',
    'unnecessary': 'unnecessary',
    'unpack': 'unpack',
    'unpaid': 'unpaid',
    'unpopular': 'unpopular',
    'unprecedented': 'unprecedented',
    'unrest': 'unrest',
    'until': 'until',
    'untill': 'until',
    'unusual': 'unusual',
    'unwilling': 'unwilling',
    'up': 'up',
    'update': 'update',
    'upgrade': 'upgrade',
    'uphold': 'uphold',
    'upon': 'upon',
    'upper': 'upper',
    'upright': 'upright',
    'uproar': 'uproar',
    'upset': 'upset',
    'upside': 'upside',
    'upstairs': 'upstairs',
    'upstream': 'upstream',
    'uptown': 'uptown',
    'upward': 'upward',
    'urban': 'urban',
    'urge': 'urge',
    'urgent': 'urgent',
    'urine': 'urine',
    'us': 'us',
    'usage': 'usage',
    'use': 'use',
    'useing': 'using',
    'useful': 'useful',
    'useless': 'useless',
    'user': 'user',
    'usual': 'usual',
    'usually': 'usually',
    'utensil': 'utensil',
    'utility': 'utility',
    'utilize': 'utilize',
    'utmost': 'utmost',
    'utter': 'utter',
    'utterly': 'utterly',
    'vacant': 'vacant',
    'vacation': 'vacation',
    'vaccine': 'vaccine',
    'vacuum': 'vacuum',
    'vague': 'vague',
    'vain': 'vain',
    'valid': 'valid',
    'valley': 'valley',
    'valuable': 'valuable',
    'value': 'value',
    'valve': 'valve',
    'van': 'van',
    'vanish': 'vanish',
    'vanity': 'vanity',
    'vapor': 'vapor',
    'variable': 'variable',
    'variant': 'variant',
    'variation': 'variation',
    'varied': 'varied',
    'variety': 'variety',
    'various': 'various',
    'vary': 'vary',
    'vase': 'vase',
    'vast': 'vast',
    'vault': 'vault',
    'vector': 'vector',
    'vegetable': 'vegetable',
    'vehicle': 'vehicle',
    'veil': 'veil',
    'vein': 'vein',
    'velvet': 'velvet',
    'vendor': 'vendor',
    'venture': 'venture',
    'venue': 'venue',
    'verb': 'verb',
    'verbal': 'verbal',
    'verdict': 'verdict',
    'verge': 'verge',
    'verify': 'verify',
    'verse': 'verse',
    'version': 'version',
    'versus': 'versus',
    'vertical': 'vertical',
    'very': 'very',
    'vessel': 'vessel',
    'veteran': 'veteran',
    'veterinary': 'veterinary',
    'veto': 'veto',
    'via': 'via',
    'vibrant': 'vibrant',
    'vibrate': 'vibrate',
    'vice': 'vice',
    'victim': 'victim',
    'victory': 'victory',
    'video': 'video',
    'view': 'view',
    'viewer': 'viewer',
    'viewpoint': 'viewpoint',
    'vigor': 'vigor',
    'vigorous': 'vigorous',
    'vile': 'vile',
    'village': 'village',
    'villain': 'villain',
    'vine': 'vine',
    'vinegar': 'vinegar',
    'violate': 'violate',
    'violation': 'violation',
    'violence': 'violence',
    'violent': 'violent',
    'violet': 'violet',
    'violin': 'violin',
    'viral': 'viral',
    'virgin': 'virgin',
    'virtual': 'virtual',
    'virtue': 'virtue',
    'virus': 'virus',
    'visa': 'visa',
    'visibility': 'visibility',
    'visible': 'visible',
    'vision': 'vision',
    'visit': 'visit',
    'visitor': 'visitor',
    'visual': 'visual',
    'visualize': 'visualize',
    'vital': 'vital',
    'vivid': 'vivid',
    'vocal': 'vocal',
    'vocation': 'vocation',
    'voice': 'voice',
    'void': 'void',
    'volatile': 'volatile',
    'volcano': 'volcano',
    'volley': 'volley',
    'voltage': 'voltage',
    'volume': 'volume',
    'voluntary': 'voluntary',
    'volunteer': 'volunteer',
    'vomit': 'vomit',
    'vote': 'vote',
    'voter': 'voter',
    'vouch': 'vouch',
    'voucher': 'voucher',
    'vow': 'vow',
    'vowel': 'vowel',
    'voyage': 'voyage',
    'vulgar': 'vulgar',
    'vulnerable': 'vulnerable',
    'wade': 'wade',
    'wafer': 'wafer',
    'wage': 'wage',
    'wagon': 'wagon',
    'wail': 'wail',
    'waist': 'waist',
    'wait': 'wait',
    'waiter': 'waiter',
    'wake': 'wake',
    'waken': 'waken',
    'walk': 'walk',
    'wall': 'wall',
    'wallet': 'wallet',
    'walnut': 'walnut',
    'waltz': 'waltz',
    'wand': 'wand',
    'wander': 'wander',
    'want': 'want',
    'war': 'war',
    'warden': 'warden',
    'warm': 'warm',
    'warmth': 'warmth',
    'warn': 'warn',
    'warning': 'warning',
    'warrant': 'warrant',
    'warrior': 'warrior',
    'wary': 'wary',
    'wash': 'wash',
    'waste': 'waste',
    'watch': 'watch',
    'water': 'water',
    'waterfall': 'waterfall',
    'waterproof': 'waterproof',
    'watt': 'watt',
    'wave': 'wave',
    'waver': 'waver',
    'wavy': 'wavy',
    'wax': 'wax',
    'way': 'way',
    'we': 'we',
    'weak': 'weak',
    'weaken': 'weaken',
    'weakness': 'weakness',
    'wealth': 'wealth',
    'wealthy': 'wealthy',
    'weapon': 'weapon',
    'wear': 'wear',
    'weary': 'weary',
    'weather': 'weather',
    'weave': 'weave',
    'weaver': 'weaver',
    'web': 'web',
    'website': 'website',
    'wed': 'wed',
    'wedding': 'wedding',
    'wedge': 'wedge',
    'wednesday': 'Wednesday',
    'weed': 'weed',
    'week': 'week',
    'weekday': 'weekday',
    'weekend': 'weekend',
    'weekly': 'weekly',
    'weep': 'weep',
    'weigh': 'weigh',
    'weight': 'weight',
    'weird': 'weird',
    'welcome': 'welcome',
    'welfare': 'welfare',
    'well': 'well',
    'went': 'go',
    'wept': 'weep',
    'were': 'are',
    'west': 'west',
    'western': 'western',
    'wet': 'wet',
    'whale': 'whale',
    'wharf': 'wharf',
    'what': 'what',
    'whatever': 'whatever',
    'wheat': 'wheat',
    'wheel': 'wheel',
    'when': 'when',
    'whenever': 'whenever',
    'where': 'where',
    'wheras': 'whereas',
    'whereas': 'whereas',
    'wherever': 'wherever',
    'whether': 'whether',
    'which': 'which',
    'wich': 'which',
    'whichever': 'whichever',
    'while': 'while',
    'whim': 'whim',
    'whine': 'whine',
    'whip': 'whip',
    'whirl': 'whirl',
    'whisk': 'whisk',
    'whisker': 'whisker',
    'whiskey': 'whiskey',
    'whisper': 'whisper',
    'whistle': 'whistle',
    'white': 'white',
    'who': 'who',
    'whoever': 'whoever',
    'whole': 'whole',
    'whom': 'whom',
    'whose': 'whose',
    'wicked': 'wicked',
    'wide': 'wide',
    'widely': 'widely',
    'widen': 'widen',
    'widespread': 'widespread',
    'widow': 'widow',
    'widower': 'widower',
    'width': 'width',
    'wife': 'wife',
    'wild': 'wild',
    'wildly': 'wildly',
    'will': 'will',
    'willing': 'willing',
    'willow': 'willow',
    'win': 'win',
    'wince': 'wince',
    'wind': 'wind',
    'window': 'window',
    'windy': 'windy',
    'wine': 'wine',
    'wing': 'wing',
    'wink': 'wink',
    'winner': 'winner',
    'winter': 'winter',
    'wipe': 'wipe',
    'wire': 'wire',
    'wireless': 'wireless',
    'wisdom': 'wisdom',
    'wise': 'wise',
    'wisely': 'wisely',
    'wish': 'wish',
    'wisp': 'wisp',
    'wit': 'wit',
    'witch': 'witch',
    'with': 'with',
    'withdraw': 'withdraw',
    'withdrawal': 'withdrawal',
    'wither': 'wither',
    'within': 'within',
    'without': 'without',
    'witness': 'witness',
    'witty': 'witty',
    'wives': 'wife',
    'wizard': 'wizard',
    'woke': 'wake',
    'woken': 'wake',
    'wolf': 'wolf',
    'woman': 'woman',
    'women': 'woman',
    'wonder': 'wonder',
    'wonderful': 'wonderful',
    'wont': "won't",
    'wood': 'wood',
    'wooden': 'wooden',
    'woodwork': 'woodwork',
    'wool': 'wool',
    'woolen': 'woolen',
    'word': 'word',
    'wordy': 'wordy',
    'work': 'work',
    'worker': 'worker',
    'workforce': 'workforce',
    'working': 'working',
    'workout': 'workout',
    'workplace': 'workplace',
    'workshop': 'workshop',
    'world': 'world',
    'worldwide': 'worldwide',
    'worm': 'worm',
    'worn': 'wear',
    'worried': 'worried',
    'worry': 'worry',
    'worse': 'worse',
    'worsen': 'worsen',
    'worship': 'worship',
    'worst': 'worst',
    'worth': 'worth',
    'worthwhile': 'worthwhile',
    'worthy': 'worthy',
    'would': 'would',
    'wound': 'wound',
    'wove': 'weave',
    'woven': 'weave',
    'wrap': 'wrap',
    'wrapper': 'wrapper',
    'wrath': 'wrath',
    'wreath': 'wreath',
    'wreck': 'wreck',
    'wrench': 'wrench',
    'wrestle': 'wrestle',
    'wretched': 'wretched',
    'wriggle': 'wriggle',
    'wring': 'wring',
    'wrinkle': 'wrinkle',
    'wrist': 'wrist',
    'write': 'write',
    'writer': 'writer',
    'writhe': 'writhe',
    'written': 'write',
    'wrong': 'wrong',
    'wrote': 'write',
    'wrung': 'wring',
    'yacht': 'yacht',
    'yard': 'yard',
    'yarn': 'yarn',
    'year': 'year',
    'yearly': 'yearly',
    'yearn': 'yearn',
    'yeast': 'yeast',
    'yell': 'yell',
    'yellow': 'yellow',
    'yelp': 'yelp',
    'yes': 'yes',
    'yesterday': 'yesterday',
    'yet': 'yet',
    'yield': 'yield',
    'yoke': 'yoke',
    'yolk': 'yolk',
    'you': 'you',
    'young': 'young',
    'youngster': 'youngster',
    'your': 'your',
    'yours': 'yours',
    'yourself': 'yourself',
    'youth': 'youth',
    'youthful': 'youthful',
    'zeal': 'zeal',
    'zealous': 'zealous',
    'zebra': 'zebra',
    'zero': 'zero',
    'zest': 'zest',
    'zinc': 'zinc',
    'zone': 'zone',
    'zoo': 'zoo',
    'zoom': 'zoom',
    'sequensing': 'sequencing',
    'amplifcation': 'amplification',
    'hybrization': 'hybridization',
    'denaturtion': 'denaturation',
    'anealing': 'annealing',
    'elongtion': 'elongation',
    'purifcation': 'purification',
    'centrifigation': 'centrifugation',
    'electrophresis': 'electrophoresis',
    'chromatograpy': 'chromatography',
    'spectophotometer': 'spectrophotometer',
    'fluoroscence': 'fluorescence',
    'oligonucletide': 'oligonucleotide',
    'nucletide': 'nucleotide',
    'restiction': 'restriction',
    'fragmenttion': 'fragmentation',
    'transformtion': 'transformation',
    'clonning': 'cloning',
    'genom': 'genome',
    'proteom': 'proteome',
    'epigenom': 'epigenome',
    'microbiom': 'microbiome',
    'phylogentic': 'phylogenetic',
    'homologus': 'homologous',
    'orthologus': 'orthologous',
    'paralogus': 'paralogous',
    'heterologus': 'heterologous',
    'polymorhpism': 'polymorphism',
    'mutaion': 'mutation',
    'varaint': 'variant',
    'allel': 'allele',
    'genotye': 'genotype',
    'phenotye': 'phenotype',
    'haplotye': 'haplotype',
    'consumbles': 'consumables',
    'purifcation': 'purification',
    'centrifigation': 'centrifugation',
    'electrophresis': 'electrophoresis',
    'chromatograpy': 'chromatography',
    'spectophotometer': 'spectrophotometer',
    'fluoroscence': 'fluorescence',
    'hybrization': 'hybridization',
    'denaturtion': 'denaturation',
    'anealing': 'annealing',
    'elongtion': 'elongation',
    'transcriptom': 'transcriptome',
    'metabolom': 'metabolome',
    'mgisp': 'MGISP',
    'dnblab': 'DNBelab',
    'resuspend': 'resuspend',
    'resuspension': 'resuspension',
    'demulsification': 'demulsification',
    'standardmps': 'StandardMPS',
    'schtcr': 'scTCR',
}

FORCED_MISSPELLINGS = {
    'bindind',
    'calibratation',
    'complet',
    'deteced',
    'equipement',
    'instalation',
    'keeped',
    'maintainance',
    'performace',
    'platfoms',
    'sensetivity',
    'sensitivty',
    'consumbles',
}


_purge_known_typos_from_dictionary(spell)

TERM_VARIANT_CORRECTIONS = {
    't-regent': 'T-Reagent',
    'highthroughput': 'high-throughput',
    'widebore': 'wide-bore',
    'usersupplied': 'user-supplied',
}


def _is_technical_term(word):
    """检查是否是技术文档常用术语"""
    token = str(word or '').strip('.')
    return _is_protected_technical_token(token)


def _is_domain_abbreviation(word):
    token = word.strip('.').lower()
    return token in DOMAIN_ABBREVIATIONS


def _normalize_for_check(word):
    """标准化单词用于拼写检查"""
    w = word.strip('.')
    return w.lower()


def _should_skip_match_word(word):
    token = str(word or '').strip('.,;:()[]{}"\'').strip()
    if not token:
        return True
    if re.fullmatch(r'[Xx]{3,}', token):
        return True
    if re.fullmatch(r'[A-Z]{2,8}', token):
        return True
    if re.fullmatch(r'Qty', token):
        return True
    return False


def _extract_chapter(content, position):
    lines = content[:position].split('\n')
    for i in range(len(lines) - 1, max(-1, len(lines) - 25), -1):
        line = lines[i].strip()
        if not line:
            continue
        if line.startswith('#'):
            return line.lstrip('#').strip()
        if re.match(r'^\d+(?:\.\d+)*(?:[\)\.])?\s*[A-Z][^\n]{2,}$', line):
            return re.sub(r'^(\d+(?:\.\d+)*)([A-Z])', r'\1 \2', line)
    return ''


def _is_dictionary_word(token):
    lowered = token.lower()
    if not lowered:
        return False
    if lowered in _JOINER_SMALL_WORDS:
        return True
    if _is_technical_term(token):
        return True
    if _is_domain_abbreviation(token):
        return True
    return lowered in spell


def _transposition_variants(word):
    """返回相邻字母换位产生的全部变体（保留原始大小写形态）。"""
    if len(word) < 3:
        return set()
    variants = set()
    for index in range(len(word) - 1):
        left, right = word[index], word[index + 1]
        if left.isalpha() is False or right.isalpha() is False or left == right:
            continue
        chars = list(word)
        chars[index], chars[index + 1] = right, left
        variants.add(''.join(chars))
    return variants


def _collect_in_document_vocabulary(content):
    """收集文档内已确认合法的英文词，作为拼写判定的内部参照。

    只收「非词典错拼、非技术术语、非缩写」的普通词。专有名词与领域缩写
    必须排除——它们常以非标准拼写出现（型号、试剂名、人名），
    用它们当基准会把正确写法判成错拼。
    """
    vocabulary = set()
    for match in re.finditer(r"[A-Za-z]{4,}", content or ''):
        lowered = _normalize_for_check(match.group(0))
        if len(lowered) < 4:
            continue
        if lowered in COMMON_MISSPELLINGS or lowered in FORCED_MISSPELLINGS:
            continue
        if is_whitelisted(lowered) or _is_technical_term(lowered) or _is_domain_abbreviation(lowered):
            continue
        try:
            if _is_dictionary_word(lowered):
                vocabulary.add(lowered)
        except TypeError:
            # 词典对象不支持成员判定时（自定义/桩实现）跳过，
            # 不能让词表收集拖垮整条拼写检查链路。
            continue
    return vocabulary


def _find_transposition_spelling_issues(content, seen_issue_keys):
    """相邻字母换位型拼写错误（SPELL-TRANS）。

    典型：`Ilde` → `Idle`。这类错误词典无法枚举——拼写检查库的 candidates
    对 `ilde` 虽能给出 `idle`，但 issue 是否上报取决于具体文档上下文，
    且 4 字母短词在 PDF 场景会被长度门槛整体拦下。

    判定方式：用**本文档内已合法使用的词**作为基准。若文档某处写 Idle，
    另一处写 Ilde，且 Ilde 不在任何词典中，则后一处置信为换位错误。
    这样既不依赖外部词典，也不误判专有名词——专有名词在基准集里
    已被显式排除，不会被当作 Ilde 的正确写法。
    """
    issues = []
    if not content:
        return issues

    vocabulary = _collect_in_document_vocabulary(content)
    if not vocabulary:
        return issues

    for match in re.finditer(r"[A-Za-z]{4,}", content):
        word = match.group(0)
        lowered = _normalize_for_check(word)
        if lowered in vocabulary or lowered in COMMON_MISSPELLINGS:
            continue
        if is_whitelisted(word) or _is_technical_term(word) or _is_domain_abbreviation(word):
            continue
        try:
            known_word = _is_dictionary_word(lowered)
        except TypeError:
            known_word = False
        if known_word or _is_extraction_artifact(word):
            continue
        if _should_skip_match_word(word):
            continue

        candidates = {
            variant.lower() for variant in _transposition_variants(word)
        } & vocabulary
        if not candidates:
            continue

        correct = sorted(candidates)[0]
        context = _build_spelling_context(content, match.start(), match.end())
        if _should_skip_spelling_issue(word, context, 'pdf', ignore_short_word_gate=True):
            # 换位判定依据是「文档内合法词表」，比长度启发式更强，
            # 因此忽略 PDF 的 ≤4 字符短词门槛；但其余误报防线仍然生效。
            continue

        dedupe_key = (lowered, 'transposition', match.start())
        if dedupe_key in seen_issue_keys:
            continue
        seen_issue_keys.add(dedupe_key)

        chapter = _extract_chapter(content, match.start())
        issues.append({
            "severity": "serious",
            "category": "拼写/用词错误",
            "rule": "SPELL-TRANS",
            "chapter": chapter,
            "original_text": word,
            "context": context,
            "suggestion": _format_spelling_suggestion(word, context, [correct], '确定'),
            "description": (
                f"原文片段：'{context}'；[{word}] 不在英文词典中，"
                f"但与本文档中已使用的 {correct} 构成相邻字母换位关系，"
                f"判断为拼写错误；建议修改为：[{correct}]。"
            ),
            "audit_basis": "英文拼写规范",
            "confidence": 90,
            "source": "spellcheck",
            "position": f"{match.start()}-{match.end()}"
        })
    return issues


def _is_extraction_artifact(word):
    lowered = word.lower()
    if not lowered.startswith('y') or len(word) <= 2:
        return False
    rest = word[1:]
    if not rest:
        return False
    return (
        _is_dictionary_word(rest.lower())
        or _is_technical_term(rest)
        or _is_domain_abbreviation(rest)
        or rest.lower() in COMMON_MISSPELLINGS
    )


def _looks_like_joined_words(word):
    lowered = word.lower()
    if len(lowered) < 5 or not lowered.isalpha():
        return False

    memo = {}

    def can_split(start, parts):
        key = (start, parts)
        if key in memo:
            return memo[key]
        if start == len(lowered):
            return parts >= 2
        if parts >= 3:
            return False

        upper = min(len(lowered), start + 12)
        for end in range(start + 2, upper + 1):
            piece = lowered[start:end]
            if not _is_dictionary_word(piece):
                continue
            piece_len = end - start
            if piece_len > 4 and piece not in _JOINER_SMALL_WORDS:
                continue
            if can_split(end, parts + 1):
                memo[key] = True
                return True

        memo[key] = False
        return False

    return can_split(0, 0)


def _should_skip_spelling_issue(word, context, file_type=None, ignore_short_word_gate=False):
    """判断该拼写候选是否应当跳过。

    `ignore_short_word_gate=True` 时只跳过「PDF 场景 ≤4 字符短词」这一条
    长度启发式，其余检查（白名单、缩写、提取伪影、URL、连词伪影等）
    仍然全部生效。该开关供换位拼写检测使用——换位判定依据是文档内
    合法词表，比长度启发式更强，但不应绕过其余误报防线。
    """
    if is_whitelisted(word) or _is_domain_abbreviation(word) or _is_extraction_artifact(word):
        return True

    if _normalize_for_check(word) == 'mixedly':
        return True

    if _normalize_for_check(word) == 'equipement' and re.search(r'personal\s+protective\s+equipement\s*\(\s*PPE\s*\)', context or '', re.IGNORECASE):
        return True

    if _normalize_for_check(word) in FORCED_MISSPELLINGS:
        return False

    if re.search(r'@|https?://|www\.', context or '', re.IGNORECASE):
        return True

    right_fragment_match = re.search(rf'\b{re.escape(word)}\s+([a-z]{{1,6}})\b', context, re.IGNORECASE)
    if right_fragment_match:
        joined = f"{word}{right_fragment_match.group(1)}"
        if _is_dictionary_word(joined) or _is_technical_term(joined) or joined.lower() in COMMON_MISSPELLINGS:
            return True

    left_fragment_match = re.search(rf'\b([a-z]{{1,6}})\s+{re.escape(word)}\b', context, re.IGNORECASE)
    if left_fragment_match:
        joined = f"{left_fragment_match.group(1)}{word}"
        if _is_dictionary_word(joined) or _is_technical_term(joined) or joined.lower() in COMMON_MISSPELLINGS:
            return True

    normalized = _normalize_for_check(word)
    if (
        file_type == 'pdf'
        and len(normalized) <= 4
        and normalized not in FORCED_MISSPELLINGS
        and normalized not in COMMON_MISSPELLINGS
        and not ignore_short_word_gate
    ):
        return True

    if file_type != 'pdf':
        return False

    if word.lower() in _PDF_SPELL_SKIP_WORDS:
        return True

    # 相邻字母换位可构成词典中的合法词（Mismacth -> Mismatch）时，
    # 这是拼写错误的强信号，不能被“疑似拼合词”启发式吞掉。
    if any(_is_dictionary_word(variant) for variant in _transposition_variants(word)):
        return False

    if _looks_like_joined_words(word):
        return True

    if file_type == 'pdf' and re.fullmatch(r'[A-Z][a-z]+[A-Z]{2,}[A-Za-z0-9-]*', word):
        return True

    lowered = word.lower()
    fragment_hits = sum(1 for fragment in _PDF_TECH_FRAGMENTS if fragment in lowered)
    if fragment_hits >= 2:
        return True
    if lowered.endswith('dnb') and lowered[:2] in {'of', 'to', 'in'}:
        return True
    if lowered.startswith('coli') and 'and' in lowered:
        return True
    if re.match(r'^(?:ii|iii|iv|vi)+[a-z]+$', lowered):
        return True
    return False


def _build_spelling_context(content, start, end, radius=90):
    context_start = max(0, start - radius)
    context_end = min(len(content), end + radius)
    return re.sub(r'\s+', ' ', content[context_start:context_end]).strip()


def _normalize_compact_letters(text):
    return re.sub(r'[^a-z]', '', str(text or '').lower())


def _has_correct_term_variant_in_document(content, correct):
    compact_correct = _normalize_compact_letters(correct)
    if not compact_correct:
        return False

    content_text = str(content or '')
    if compact_correct in _normalize_compact_letters(content_text):
        return True

    pieces = [piece for piece in re.split(r'[-\s]+', str(correct or '')) if piece]
    if len(pieces) >= 2:
        flex = r'[-\s\u00ad]*'.join(re.escape(piece) for piece in pieces)
        if re.search(flex, content_text, re.IGNORECASE):
            return True
    return False


def _format_spelling_suggestion(word, context, suggestions, certainty='疑似'):
    suggestion_part = '、'.join(str(item) for item in suggestions if item)
    return suggestion_part


def _find_pdf_fixed_phrase_issues(content, seen_issue_keys):
    issues = []
    for pattern, correct in _PDF_FIXED_PHRASE_MISSPELLINGS:
        for match in pattern.finditer(content or ''):
            original_text = match.group(0)
            normalized = _normalize_for_check(original_text)
            dedupe_key = (normalized, 'spell-phrase', match.start())
            if dedupe_key in seen_issue_keys:
                continue
            seen_issue_keys.add(dedupe_key)
            context = _build_spelling_context(content, match.start(), match.end())
            if _should_skip_spelling_issue(original_text, context, 'pdf'):
                continue
            chapter = _extract_chapter(content, match.start())
            issues.append({
                "severity": "serious",
                "category": "拼写/用词错误",
                "rule": "SPELL-PHRASE",
                "chapter": chapter,
                "original_text": original_text,
                "context": context,
                "suggestion": _format_spelling_suggestion(original_text, context, [correct], '确定'),
                "description": f"原文片段：'{context}'；疑似错误短语：[{original_text}]；建议修改为：[{correct}]；是否确定：确定。",
                "audit_basis": "英文拼写规范",
                "confidence": 98,
                "source": "spellcheck",
                "position": f"{match.start()}-{match.end()}"
            })
    return issues


def find_fixed_phrase_spans(content, words=None):
    """找出固定短语表已覆盖的**错词位置**。

    返回 {错词小写: [(start, end), ...]}。

    用途：知识库错词通道（`knowledge_typo_rules`）需要避开平台已报过的
    位置，避免同一处缺陷被两条规则各报一次（实测 `waster container`
    会被 SPELL-PHRASE 检出，知识库层再报一次就是重复上报）。

    `words` 为 None 时返回全部固定短语命中的错词位置；传入具体词列表时
    只返回这些词的命中位置（省去无用扫描）。
    """
    result: dict[str, list[tuple[int, int]]] = {}
    wanted = {str(w).lower() for w in words} if words else None
    for pattern, _correct in _PDF_FIXED_PHRASE_MISSPELLINGS:
        for match in pattern.finditer(content or ''):
            token = match.group(0)
            # 取短语里第一个「像单词」的片段作为错词定位（waster container → waster）
            hit_word = None
            for piece in re.findall(r"[A-Za-z][A-Za-z\-']+", token):
                if wanted is None or piece.lower() in wanted:
                    hit_word = piece
                    break
            if not hit_word:
                continue
            key = hit_word.lower()
            result.setdefault(key, []).append((match.start(), match.end()))
    return result


def add_runtime_whitelist_terms(terms):
    added = []
    with _WHITELIST_LOCK:
        for term in terms or []:
            token = str(term or '').strip()
            if not token:
                continue
            if token in _RUNTIME_WHITELIST_TERMS:
                continue
            _RUNTIME_WHITELIST_TERMS.add(token)
            _TECH_TERMS_EXACT.add(token)
            added.append(token)

    if added:
        spell.word_frequency.load_words(sorted(added))
    return added


def add_runtime_whitelist_term(term):
    return bool(add_runtime_whitelist_terms([term]))


def reload_whitelist_from_disk():
    words = {
        str(word or '').strip()
        for word in _load_whitelist_words_from_json()
        if str(word or '').strip()
    }
    with _WHITELIST_LOCK:
        _RUNTIME_WHITELIST_TERMS.clear()
        _RUNTIME_WHITELIST_TERMS.update(words)
        _TECH_TERMS_EXACT.clear()
        _TECH_TERMS_EXACT.update(_build_exact_whitelist_terms(_RUNTIME_WHITELIST_TERMS))
        _load_whitelist_into_dictionary(_TECH_TERMS_EXACT, reset=True)


def _mask_markdown_noise(content):
    if not content:
        return content

    masked = content

    def _replace_with_spaces(match):
        return ' ' * (match.end() - match.start())

    patterns = [
        r'```[\s\S]*?```',
        r'`[^`\n]+`',
        r'!\[[^\]]*\]\([^\)]+\)',
        r'\[[^\]]+\]\([^\)]+\)',
    ]
    for pattern in patterns:
        masked = re.sub(pattern, _replace_with_spaces, masked)
    return masked


def _collect_word_matches(content):
    matches = {}
    for match in re.finditer(r"[a-zA-Z]+(?:'[a-zA-Z]+)?", content or ''):
        normalized = _normalize_for_check(match.group(0))
        matches.setdefault(normalized, []).append(match)
    return matches


def _get_spelling_suggestions(word):
    normalized = _normalize_for_check(word)
    suggestions = []
    seen_lower = set()
    for candidate in spell.candidates(word) or []:
        candidate_text = str(candidate or '').strip()
        if not candidate_text:
            continue
        lowered = candidate_text.lower()
        if lowered == normalized or lowered in seen_lower:
            continue
        suggestions.append(candidate_text)
        seen_lower.add(lowered)
        if len(suggestions) >= 3:
            break
    return suggestions


def _find_pdf_split_word_issues(content, seen_issue_keys):
    issues = []
    if not content:
        return issues

    patterns = [
        re.compile(r'\b([A-Za-z]{2,12})\s+([a-z]{1,2})\b'),
        re.compile(r'\b([a-z])\s+([a-z]{2,12})\b'),
    ]

    for pattern in patterns:
        for match in pattern.finditer(content):
            original = match.group(0)
            left = match.group(1)
            right = match.group(2)
            joined = f'{left}{right}'
            normalized_joined = _normalize_for_check(joined)

            if len(joined) < 4 or not joined.isalpha():
                continue
            if is_whitelisted(joined) or _is_domain_abbreviation(joined):
                continue
            if not (_is_dictionary_word(joined) or normalized_joined in COMMON_MISSPELLINGS or _is_technical_term(joined)):
                continue
            if _is_dictionary_word(left) and _is_dictionary_word(right):
                continue

            context = _build_spelling_context(content, match.start(), match.end())
            if re.search(r'\b(?:Table|Figure|Chapter|Contents|Cat\.?\s*No\.?|Pos\d+)\b', context, re.IGNORECASE):
                continue

            dedupe_key = (normalized_joined, 'split-spell', match.start())
            if dedupe_key in seen_issue_keys:
                continue
            seen_issue_keys.add(dedupe_key)

            issues.append({
                "severity": "serious",
                "category": "拼写/用词错误",
                "rule": "SPELL-SPLIT",
                "chapter": _extract_chapter(content, match.start()),
                "original_text": original,
                "context": context,
                "suggestion": joined,
                "description": f"原文片段：'{context}'；疑似被空格拆开的单词：[{original}]；建议修改为：[{joined}]。",
                "audit_basis": "英文拼写规范",
                "confidence": 92,
                "source": "spellcheck",
                "position": f"{match.start()}-{match.end()}"
            })

    return issues


def _find_term_variant_issues(content, seen_issue_keys):
    issues = []
    if not content:
        return issues

    for wrong, correct in TERM_VARIANT_CORRECTIONS.items():
        if _has_correct_term_variant_in_document(content, correct):
            continue
        for match in re.finditer(r'\b' + re.escape(wrong) + r'\b', content, re.IGNORECASE):
            original = match.group(0)
            context = _build_spelling_context(content, match.start(), match.end())
            dedupe_key = (wrong, 'term-variant', match.start())
            if dedupe_key in seen_issue_keys:
                continue
            seen_issue_keys.add(dedupe_key)
            issues.append({
                "severity": "serious",
                "category": "拼写/用词错误",
                "rule": "SPELL-TERM",
                "chapter": _extract_chapter(content, match.start()),
                "original_text": original,
                "context": context,
                "suggestion": correct,
                "description": f"原文片段：'{context}'；术语写法疑似错误：[{original}]；建议修改为：[{correct}]。",
                "audit_basis": "术语与英文拼写一致性",
                "confidence": 94,
                "source": "spellcheck",
                "position": f"{match.start()}-{match.end()}"
            })

    return issues


# 粘连词拆分的最低词频：两段都必须是常用词，才允许判为「两个词粘在一起」。
# 低频词参与切分会产生大量伪建议（如把生僻品牌名拆开），因此宁可漏报。
_JOIN_SPLIT_MIN_FREQ = 300
# 上限按「不同词」计，而非 issue 条数：同一词在文档多处出现是位置不同的独立问题，
# 但不应吃掉其他词的名额。实测 001187 全文：Deepwell 一处连报 4 次占满 8 条上限，
# 后面的真问题 Doormonitoring（人工批注 p54「单词粘连」）被静默截断。
_JOIN_SPLIT_MAX_ISSUES = 8


def detect_joined_words(content, file_type=None):
    """检测两个常见英文单词粘连成一个词（如 `communicationport` → `communication port`）。

    与拼写检查互补：`_should_skip_spelling_issue` 会把粘连词静默跳过以免误报，
    本函数专门把这些被跳过的词捞出来，用更严格的条件单独上报：

    1. 原词必须是词典 unknown（合法词 interface/software 直接排除）；
    2. 必须存在切分，且两段都是**高频**词典词（频率门槛过滤生僻拼接）；
    3. 合理切分必须唯一（多种切分如 namesand → name+sand / names+and 时放弃）；
    4. 复用既有白名单/术语/缩写/URL/货号防线，避免误报品牌与型号。
    """
    issues = []
    if not content:
        return issues
    seen_words: set[str] = set()

    for match in re.finditer(r"\b[A-Za-z]{8,}\b", content):
        word = match.group(0)
        lowered = word.lower()

        if is_whitelisted(word) or _is_domain_abbreviation(word) or _is_technical_term(word):
            continue
        if _normalize_for_check(word) in FORCED_MISSPELLINGS or _normalize_for_check(word) in COMMON_MISSPELLINGS:
            continue
        if word.lower() in _PDF_SPELL_SKIP_WORDS:
            continue

        context = _build_spelling_context(content, match.start(), match.end())
        if re.search(r"@|https?://|www\.", context or "", re.IGNORECASE):
            continue

        # 关键前置：合法词不进粘连通道（interface/device/software 在这里被排除）。
        if lowered not in spell.unknown([lowered]):
            continue

        candidates = []
        for i in range(2, len(lowered) - 1):
            left, right = lowered[:i], lowered[i:]
            if left not in spell or right not in spell:
                continue
            if spell.word_frequency[left] < _JOIN_SPLIT_MIN_FREQ:
                continue
            if spell.word_frequency[right] < _JOIN_SPLIT_MIN_FREQ:
                continue
            candidates.append((left, right, spell.word_frequency[left] + spell.word_frequency[right]))
        if not candidates:
            continue
        candidates.sort(key=lambda item: -item[2])
        if len(candidates) > 1:
            # 多切分时只有「最优切分词频压倒性领先（≥3 倍）」才采信，
            # 避免 namesand → name+sand / names+and 这类歧义词制造错误建议。
            if candidates[0][2] < candidates[1][2] * 3:
                continue

        left, right, _score = candidates[0]
        suggestion = f"{left} {right}"
        if suggestion.lower() == lowered:
            continue
        # 上限按不同词计：同词多处出现仍各自成 issue（位置不同），但不重复占名额。
        if lowered not in seen_words and len(seen_words) >= _JOIN_SPLIT_MAX_ISSUES:
            continue
        seen_words.add(lowered)
        issues.append({
            "severity": "general",
            "category": "拼写/用词错误",
            "rule": "SPELL-JOIN",
            "chapter": _extract_chapter(content, match.start()),
            "original_text": word,
            "context": context,
            "suggestion": suggestion,
            "description": f"疑似两个单词粘连：`{word}` 可拆为 `{left}` 与 `{right}`。",
            "audit_basis": "英文单词书写规范",
            "confidence": 85,
            "source": "spellcheck",
            "status": "pending",
            "position": f"{match.start()}-{match.end()}",
        })
        # 末尾 break 移除：上限已由上方「不同词」计数控制。保留按全文扫描，
        # 保证文档后段出现的粘连词不会因前段同词重复而被截断。

    return issues


def check_spelling(content, min_word_length=3, file_type=None):
    """
    检查英文文档的拼写错误
    返回拼写错误列表
    """
    issues = []
    seen_issue_keys = set()

    if file_type == 'pdf':
        issues.extend(_find_pdf_fixed_phrase_issues(content, seen_issue_keys))
        issues.extend(_find_pdf_split_word_issues(content, seen_issue_keys))

    phrase_starts = set()
    for issue in issues:
        if issue.get("rule") != "SPELL-PHRASE":
            continue
        try:
            start_text, _ = str(issue.get("position") or "").split("-", 1)
            phrase_starts.add(int(start_text))
        except (ValueError, TypeError):
            continue

    def _starts_at_phrase_issue(start):
        # 同一处缺陷可能同时被短语规则和单词规则命中（lees / lees than）。
        # 起点相同即视为同一处，保留信息更完整的短语结果。
        return start in phrase_starts

    issues.extend(_find_term_variant_issues(content, seen_issue_keys))
    issues.extend(_find_transposition_spelling_issues(content, seen_issue_keys))
    # 专有名词拼写（SPELL-PROP）：普通词典对品牌/产品名无效，
    # 需借助外部专有名词库确证。放在此处可复用统一的 issue 键去重。
    try:
        from app.review_engine.proper_noun_spelling import find_proper_noun_spelling_issues

        for issue in find_proper_noun_spelling_issues(
            content, file_type=file_type, min_word_length=min_word_length
        ):
            key = (
                _normalize_for_check(issue.get("original_text", "")),
                'prop',
                str(issue.get("position", "")),
            )
            if key in seen_issue_keys:
                continue
            seen_issue_keys.add(key)
            issues.append(issue)
    except Exception as e:
        print(f"[拼写检查] 专有名词拼写规则执行失败: {e}")

    for typo in FORCED_MISSPELLINGS:
        correct = COMMON_MISSPELLINGS.get(typo)
        if not correct:
            continue
        normalized = _normalize_for_check(typo)
        if normalized == _normalize_for_check(correct):
            continue
        for match in re.finditer(r'\b' + re.escape(typo) + r'\b', content, re.IGNORECASE):
            word = match.group(0)
            if len(word) < min_word_length or is_whitelisted(word):
                continue
            if _should_skip_match_word(word):
                continue
            if _is_technical_term(word) or _is_domain_abbreviation(word) or _is_extraction_artifact(word):
                continue
            context = _build_spelling_context(content, match.start(), match.end())
            if _should_skip_spelling_issue(word, context, file_type):
                continue
            dedupe_key = (normalized, 'spell', match.start())
            if dedupe_key in seen_issue_keys:
                continue
            seen_issue_keys.add(dedupe_key)
            chapter = _extract_chapter(content, match.start())
            issues.append({
                "severity": "serious",
                "category": "拼写/用词错误",
                "rule": "SPELL",
                "chapter": chapter,
                "original_text": word,
                "context": context,
                "suggestion": _format_spelling_suggestion(word, context, [correct], '确定'),
                "description": f"原文片段：'{context}'；疑似错误词：[{word}]；建议修改词：[{correct}]；是否确定：确定。",
                "audit_basis": "英文拼写规范",
                "confidence": 95,
                "source": "spellcheck",
                "position": f"{match.start()}-{match.end()}"
            })
    
    analysis_content = _mask_markdown_noise(content) if file_type == 'md' else content
    word_matches = _collect_word_matches(analysis_content)
    words = list(word_matches.keys())
    
    # 使用 spellchecker 检查
    # 词典对象异常时不能让整条拼写链路崩溃：拼写检查是辅助通道，
    # 词表实现异常（自定义对象不支持迭代/成员判定）时降级为空结果，
    # 由换位拼写等其它通道继续工作。
    try:
        misspelled = spell.unknown(words)
    except TypeError:
        misspelled = []
    if not isinstance(misspelled, (list, tuple, set, frozenset)):
        misspelled = []
    
    for word in misspelled:
        # 跳过太短的词
        if len(word) < min_word_length:
            continue

        if is_whitelisted(word):
            continue

        # 跳过技术术语白名单
        if _is_technical_term(word) or _is_domain_abbreviation(word) or _is_extraction_artifact(word):
            continue
        
        # 检查常见错误映射表
        normalized = _normalize_for_check(word)
        if normalized in COMMON_MISSPELLINGS:
            correct = COMMON_MISSPELLINGS[normalized]
            occurrences = word_matches.get(normalized, [])[:MAX_OCCURRENCES_PER_WORD]
            for match in occurrences:
                original_word = match.group(0)
                if _should_skip_match_word(original_word):
                    continue
                context = _build_spelling_context(content, match.start(), match.end())
                if _should_skip_spelling_issue(word, context, file_type):
                    continue
                if _starts_at_phrase_issue(match.start()):
                    continue
                dedupe_key = (normalized, 'spell', match.start())
                if dedupe_key in seen_issue_keys:
                    continue
                seen_issue_keys.add(dedupe_key)
                chapter = _extract_chapter(content, match.start())
                
                issues.append({
                    "severity": "serious",
                    "category": "拼写/用词错误",
                    "rule": "SPELL",
                    "chapter": chapter,
                    "original_text": original_word,
                    "context": context,
                    "suggestion": _format_spelling_suggestion(original_word, context, [correct], '确定'),
                    "description": f"原文片段：'{context}'；疑似错误词：[{original_word}]；建议修改词：[{correct}]；是否确定：确定。",
                    "audit_basis": "英文拼写规范",
                    "confidence": 95,
                    "source": "spellcheck",
                    "position": f"{match.start()}-{match.end()}"
                })
        else:
            suggestions = _get_spelling_suggestions(word)
            if not suggestions:
                continue

            occurrences = word_matches.get(normalized, [])[:MAX_OCCURRENCES_PER_WORD]
            for match in occurrences:
                original_word = match.group(0)
                if _should_skip_match_word(original_word):
                    continue
                context = _build_spelling_context(content, match.start(), match.end())
                if _should_skip_spelling_issue(word, context, file_type):
                    continue
                if _starts_at_phrase_issue(match.start()):
                    continue
                dedupe_key = (normalized, 'spell', match.start())
                if dedupe_key in seen_issue_keys:
                    continue
                seen_issue_keys.add(dedupe_key)
                chapter = _extract_chapter(content, match.start())
                
                issues.append({
                    "severity": "general",
                    "category": "拼写/用词错误",
                    "rule": "SPELL",
                    "chapter": chapter,
                    "original_text": original_word,
                    "context": context,
                    "suggestion": _format_spelling_suggestion(original_word, context, suggestions, '疑似'),
                    "description": f"原文片段：'{context}'；疑似错误词：[{original_word}]；建议修改词：[{', '.join(suggestions)}]；是否确定：疑似。",
                    "audit_basis": "英文拼写规范",
                    "confidence": 80,
                    "source": "spellcheck",
                    "position": f"{match.start()}-{match.end()}"
                })
    
    return issues


_ABBR_VOWEL_SOUND = ABBR_VOWEL_SOUND
_WORDLIKE_CAPS = WORDLIKE_CAPS


def check_grammar_patterns(content):
    """检查技术文档中的高置信语法问题。"""
    issues = []
    seen = set()

    def add_issue(start, end, original_text, suggestion, description, confidence=80):
        key = (start, end, suggestion)
        if key in seen:
            return
        seen.add(key)
        context_start = max(0, start - 50)
        context_end = min(len(content), end + 50)
        context = content[context_start:context_end]
        issues.append({
            "severity": "general",
            "category": "冠词错误",
            "rule": "GRAMMAR",
            "chapter": _extract_chapter(content, start),
            "original_text": original_text,
            "context": context,
            "suggestion": suggestion,
            "description": description,
            "audit_basis": "英语语法规范",
            "confidence": confidence,
            "source": "grammar",
            "position": f"{start}-{end}"
        })

    for match in re.finditer(r'\b(a|an)\s+([A-Za-z][A-Za-z0-9\-]*)', content, re.IGNORECASE):
        article_raw = match.group(1)
        # 单独的大写 A 在技术说明书里多是元件/端口/图注标签（module A of、图注 A + 说明），
        # 不是冠词；大小写不敏感匹配后需排除，避免引入 "an of" 这类误报。
        if article_raw == 'A':
            continue
        article = article_raw.lower()
        noun = match.group(2)
        # all-caps 可读词（HOME/END 等 UI 词）冠词读音存在两读（/h/ 与字母名 /eɪtʃ/），
        # 与 review.py 保持一致：整词跳过冠词判定，a/an 均不报。
        if noun.isupper() and noun.isalpha() and noun.lower() in WORDLIKE_ALL_CAPS:
            continue
        vowel_sound = _is_vowel_sound(noun)
        if article == 'a' and vowel_sound:
            add_issue(match.start(), match.end(), match.group(0), f"建议改为: an {noun}", "元音发音开头的单词前应使用 an")
        if article == 'an' and not vowel_sound:
            add_issue(match.start(), match.end(), match.group(0), f"建议改为: a {noun}", "辅音发音开头的单词前应使用 a")

    return issues


def run_spelling_and_grammar_check(content, file_type=None):
    """
    综合拼写和语法检查
    返回所有发现的问题
    """
    all_issues = []
    
    # 1. 拼写检查
    spelling_issues = check_spelling(content, file_type=file_type)
    all_issues.extend(spelling_issues)

    # 1b. 粘连词检测：拼写检查会把粘连词静默跳过，这里单独捞出。
    # 用 unknown 前置 + 高频唯一切分，合法词与品牌名不会进入。
    try:
        all_issues.extend(detect_joined_words(content, file_type=file_type))
    except Exception as e:
        print(f"[拼写检查] 粘连词检测执行失败: {e}")

    # 2. 语法模式检查
    grammar_issues = check_grammar_patterns(content)
    all_issues.extend(grammar_issues)
    
    return all_issues
