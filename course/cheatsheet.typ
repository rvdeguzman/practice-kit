#import "prep.typ": *
#set page(paper: "a4", margin: 1.5cm, numbering: "1")
#set text(size: 10pt)

// Resources cuts the sheet at page starts, so every top-level section starts a new page.
#show heading.where(level: 1): it => {
  pagebreak(weak: true)
  it
}

// Number sections with `= N. Title #lec[L3–4]` to make each one a Resources document.
