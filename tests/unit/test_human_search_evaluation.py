import csv
from pathlib import Path
from tools.evaluate_human_search import evaluate, load_labels, markdown


def test_human_labels_complete():
    labels=load_labels(Path(__file__).resolve().parents[2] / "benchmarks/filing_search_human_judgments.csv")
    assert len(labels)==46
    counts={v:sum(r["human_label"]==v for r in labels.values()) for v in ("1","partial","0")}
    assert counts=={"1":41,"partial":1,"0":4}


def test_unjudged_not_counted_as_incorrect(tmp_path):
    path=tmp_path/"review.csv"
    with path.open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=["case_id","method","rank","chunk_id","excerpt"])
        writer.writeheader()
        writer.writerow({"case_id":"A","method":"lexical","rank":1,"chunk_id":"a"*64,"excerpt":"본문"})
        writer.writerow({"case_id":"A","method":"lexical","rank":2,"chunk_id":"b"*64,"excerpt":"미판정"})
    result=evaluate({("A","a"*64):{"human_label":"1","excerpt":"본문"}},path,k=2)
    assert result["summary"]["lexical"]["mean_precision_at_k"] is None
    assert result["summary"]["lexical"]["top1_direct_relevance"]==1.0


def test_partial_is_not_direct(tmp_path):
    path=tmp_path/"review.csv"
    with path.open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=["case_id","method","rank","chunk_id","excerpt"])
        writer.writeheader();writer.writerow({"case_id":"A","method":"hybrid","rank":1,"chunk_id":"c"*64,"excerpt":"내용"})
    result=evaluate({("A","c"*64):{"human_label":"partial","excerpt":"내용"}},path,k=1)
    assert result["summary"]["hybrid"]["mean_precision_at_k"]==0
    assert result["summary"]["hybrid"]["top1_partial_count"]==1
