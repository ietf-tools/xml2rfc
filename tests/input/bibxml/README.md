# Local BibXML fixtures

The reference XML snapshots in `bibxml/` and `bibxml3/` are served by the
IETF BibXML service. Each file keeps its canonical service URL in `xml:base`;
the relative XInclude paths in `elements.xml` let the test resolve the same
reference content without making an HTTP request.

The upstream `ietf-tools/bibxml` project uses the BSD 3-Clause License and
the IETF Trust copyright notice, matching this repository's `LICENSE`.
