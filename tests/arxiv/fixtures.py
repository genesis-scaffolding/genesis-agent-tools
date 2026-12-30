"""Canned arXiv Atom feed fixtures for tests.

The XML is a minimal but realistic sample — two entries, one with
affiliations matched to authors, one without. It exercises:

- Atom + arxiv + opensearch namespaces
- multiple authors
- multiple categories + a primary_category
- pdf and doi links with rel="related" title="pdf|doi"
- arxiv:doi / arxiv:comment / arxiv:journal_ref extensions
- an "Error" entry shape (used by tests to confirm is_error_feed detection)
"""

from __future__ import annotations

VALID_FEED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom"
      xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <title>ArXiv Query: search_query=all:graphene&amp;start=0&amp;max_results=10</title>
  <id>http://arxiv.org/api/query</id>
  <updated>2024-01-15T00:00:00Z</updated>
  <opensearch:totalResults>2</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>
  <opensearch:itemsPerPage>10</opensearch:itemsPerPage>
  <entry>
    <id>http://arxiv.org/abs/2401.01234v1</id>
    <title> Graphene under strain: a first-principles study </title>
    <summary>We study graphene under uniaxial strain using DFT.</summary>
    <published>2024-01-10T00:00:00Z</published>
    <updated>2024-01-12T00:00:00Z</updated>
    <author>
      <name>Alice Author</name>
      <arxiv:affiliation>MIT</arxiv:affiliation>
    </author>
    <author>
      <name>Bob Author</name>
      <arxiv:affiliation>Stanford</arxiv:affiliation>
    </author>
    <arxiv:primary_category term="cond-mat.mes-hall"/>
    <category term="cond-mat.mes-hall"/>
    <category term="cond-mat.mtrl-sci"/>
    <arxiv:comment>12 pages, 4 figures</arxiv:comment>
    <arxiv:journal_ref>Phys. Rev. B 109, 024101 (2024)</arxiv:journal_ref>
    <arxiv:doi>10.1103/PhysRevB.109.024101</arxiv:doi>
    <link href="http://arxiv.org/pdf/2401.01234v1" rel="related" title="pdf"/>
    <link href="https://doi.org/10.1103/PhysRevB.109.024101" rel="related" title="doi"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/cond-mat/0207270v2</id>
    <title>Checkerboard patterns in cuprates</title>
    <summary>A short abstract.</summary>
    <published>2002-07-22T00:00:00Z</published>
    <updated>2002-08-05T00:00:00Z</updated>
    <author><name>Charlie Author</name></author>
    <arxiv:primary_category term="cond-mat.str-el"/>
    <category term="cond-mat.str-el"/>
    <link href="http://arxiv.org/pdf/cond-mat/0207270v2" rel="related" title="pdf"/>
  </entry>
</feed>
"""


# arXiv reports API errors as a feed with a single entry titled "Error".
ERROR_FEED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Error</title>
  <id>http://arxiv.org/api/errors</id>
  <updated>2024-01-15T00:00:00Z</updated>
  <entry>
    <id>http://arxiv.org/api/error</id>
    <title>Error</title>
    <summary>bad query</summary>
    <published>2024-01-15T00:00:00Z</published>
    <updated>2024-01-15T00:00:00Z</updated>
  </entry>
</feed>
"""


MALFORMED_XML = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Missing closing tags
"""