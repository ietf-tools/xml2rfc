#!/usr/bin/env python

import copy
import difflib
import lxml
import os
import re
import sys
import tempfile
import unittest
import xml2rfc
import xml2rfc.utils

from xml2rfc.boilerplate_rfc_7841 import boilerplate_rfc_status_of_memo
from xml2rfc.walkpdf import xmldoc
from xml2rfc.writers.base import default_options, BaseV3Writer, RfcWriterError
from xml2rfc.writers import DatatrackerToBibConverter
from xml2rfc.writers.text import MAX_WIDTH
from xml2rfc.utils import strip_link_attachments
from xml2rfc.util.file import can_access, FileAccessError

try:
    from xml2rfc import debug
    assert debug
except ImportError:
    pass


# Set up options before declaring classes - some are used during class construction.
options_for_xmlrfcparser = dict()
def _load_environment():
    from os import environ
    cache_path =  environ.get('IETF_TEST_CACHE_PATH', None)
    if cache_path:
        options_for_xmlrfcparser['cache_path'] = cache_path


default_options.allow_local_file_access = True
_load_environment()


def arrstrip(arr):
    """ Strip beginning and end blanklines of an array """
    if not arr[0]: arr.pop(0)
    if not arr[-1]: arr.pop()
    return arr


def diff_test(case, valid, test, failpath, format):
    """ Compare two strings.  If not equal, fail with a useful diff and save
        second string to a file.
    """
    # The following 2 lines does the right thing for both python 2.x and 3.x
    test  = str(test)
    valid = str(valid)
    # replace the current version with something static, if present
    test  =  str(test.replace(xml2rfc.__version__, 'N.N.N'))
    validarr = [line.rstrip() for line in valid.splitlines()]
    testarr = [line.rstrip() for line in test.splitlines()]
    if testarr != validarr:
        diff = difflib.ndiff(validarr, testarr)
        fh = open(failpath, 'w')
        fh.write(test)
        fh.close()
        case.fail("Output doesn't match for %s, file saved to %s.\nDIFF:\n%s" % (format, failpath, '\n'.join(diff)))

def strip_formatting_whitespace(text):
    """ We use non-breaking space, non-breaking hyphen
        internally for formattin purposes - they need to be cleaned out
    """
    return text.replace(u'\u00A0', ' ').replace(u'\u2011', '-').replace(u'\uE060', '')

class XmlRfcDummy():
    """ Dummy rfc used for test fixtures """
    def __init__(self):
        self.pis = {
            "artworkdelimiter":	None,
            "artworklines":	"0",
            "authorship":	"yes",
            "autobreaks":	"yes",
            "background":	"" ,
            "colonspace":	"no" ,
            "comments":		"no" ,
            "docmapping":	"no",
            "editing":		"no",
            #"emoticonic":	"no",
            #"footer":		Unset
            "figurecount":      "no",
            #"header":		Unset
            "inline":		"no",
            #"iprnotified":	"no",
            "linkmailto":	"yes",
            #"linefile":	Unset
            #"needLines":       Unset
            "multiple-initials":"no",
            #"notedraftinprogress": "yes",
            "orphanlimit":      "2",
            "private":		"",
            "refparent":	"References",
            "rfcedstyle":	"no",
            #"rfcprocack":	"no",
            "sectionorphan":    "4",
            #"slides":		"no",
            "sortrefs":		"yes",  # different from default
            #"strict":		"no",
            "symrefs":		"yes",
            "tablecount":       "no",
            "text-list-symbols": "o*+-",
            "toc":		"no",
            "tocappendix":	"yes",
            "tocdepth":		"3",
            "tocindent":	"yes",
            "tocnarrow":	"yes",
            #"tocompact":	"yes",
            "tocpagebreak":	"no",
            "topblock":		"yes",
            #"typeout":		Unset
            #"useobject":	"no" ,
            "widowlimit":       "2",
        }
        self.pis["compact"] = self.pis["rfcedstyle"]
        self.pis["subcompact"] = self.pis["compact"]

    def getroot(self):
        return lxml.etree.Element('rfc')

    def getpis(self):
        return self.pis

    def parse_pi(self, pi):
        if pi.text:
            # Split text in the format 'key="val"'
            chunks = re.split(r'=[\'"]([^\'"]*)[\'"]', pi.text)
            # Create pairs from this flat list, discard last element if odd
            tmp_dict = dict(zip(chunks[::2], chunks[1::2]))
            for key, val in tmp_dict.items():
                # Update main PI state
                self.pis[key] = val
            # Return the new values added

def html_post_rendering(text):
    return text.encode('ascii', 'xmlcharrefreplace').decode('ascii')

output_format = [
    {
        "ext": "txt",
        "spacefix": xml2rfc.utils.formatXmlWhitespace,
        "unicodefix": xml2rfc.utils.safeReplaceUnicode,
        "slashfix": xml2rfc.utils.safeTagSlashedWords,
        "writer": xml2rfc.PaginatedTextRfcWriter,
        "postrendering": lambda x: x,
        "postprocesslines": "post_process_lines",
    },
    {
        "ext": "raw.txt",
        "spacefix": xml2rfc.utils.formatXmlWhitespace,
        "unicodefix": xml2rfc.utils.safeReplaceUnicode,
        "slashfix": xml2rfc.utils.safeTagSlashedWords,
        "writer": xml2rfc.RawTextRfcWriter,
        "postrendering": lambda x: x,
        "postprocesslines": "post_process_lines",
    },
    {
        "ext": "nroff",
        "spacefix": xml2rfc.utils.formatXmlWhitespace,
        "unicodefix": xml2rfc.utils.safeReplaceUnicode,
        "slashfix": xml2rfc.utils.safeTagSlashedWords,
        "writer": xml2rfc.NroffRfcWriter,
        "postrendering": lambda x: x,
        "postprocesslines": "post_process_lines",
    },
    {
        "ext": "html",
        "spacefix": lambda x: x,
        "unicodefix": xml2rfc.utils.safeReplaceUnicode,
        "slashfix": xml2rfc.utils.safeTagSlashedWords,
        "writer": xml2rfc.HtmlRfcWriter,
        "postrendering": html_post_rendering,
        "postprocesslines": "post_process_lines",
    },
]

class AnnotatedElement(lxml.etree.ElementBase):
    pis = None

class WriterElementTest(unittest.TestCase):
    """ Performs tests of isolated XML elements against text writer functions """

    def setUp(self):
        xml2rfc.log.quiet = True

    def function_test(self, name, func_name):
        """ Skeleton method for testing an XML element with a writer function """
        xmlpath = "tests/input/%s.xml" % name
        parser = lxml.etree.XMLParser()
        element_lookup = lxml.etree.ElementDefaultClassLookup(element=AnnotatedElement)
        parser.set_element_class_lookup(element_lookup)
        element = lxml.etree.parse(xmlpath, parser).getroot()
        xmlrfc = XmlRfcDummy()
        pis = xmlrfc.pis.copy()
        element.pis = pis
        elements_cache = []
        for e in element.iterdescendants():
            elements_cache.append(e)
            if e.tag is lxml.etree.PI:
                xmlrfc.parse_pi(e)
                pis = xmlrfc.pis.copy()
            else:
                if isinstance(e, AnnotatedElement):
                    e.pis = pis

        for format in output_format:
            ext = format["ext"]
            spacefix = format["spacefix"]
            unicodefix = format["unicodefix"]
            slashfix = format["slashfix"]
            writer = format["writer"](xmlrfc, quiet=True)
            testfunc = getattr(writer, func_name)
            postprocessing = getattr(writer, format["postprocesslines"])
            postrendering = format['postrendering']
            #
            validpath = "tests/valid/%s.%s" % (name, ext)
            try:
                fh = open(validpath)
            except IOError:
                fh = open(validpath, "w+")
            valid = fh.read()
            fh.close()
            #
            spacefix(element)
            unicodefix(element)
            slashfix(element)
            testfunc(element)
            output = postrendering('\n'.join(arrstrip(postprocessing(writer.buf))))  # Don't care about initial blank
            diff_test(self, valid, output, validpath.replace('valid', 'failed'), format['ext'])

    def test_references(self):
        return self.function_test('references', 'write_reference_list')

    def test_list_format(self):
        return self.function_test("list_format", "write_t_rec")

    def test_list_hanging(self):
        return self.function_test("list_hanging", "write_t_rec")

    def test_list_letters(self):
        return self.function_test("list_letters", "write_t_rec")
    
    def test_texttable_small(self):
        return self.function_test("texttable_small", "draw_table")

    def test_texttable_small_full(self):
        return self.function_test("texttable_small_full", "draw_table")

    def test_texttable_small_all(self):
        return self.function_test("texttable_small_all", "draw_table")

    def test_texttable_small_headers(self):
        return self.function_test("texttable_small_headers", "draw_table")

    def test_texttable_small_none(self):
        return self.function_test("texttable_small_none", "draw_table")

    def test_texttable_full(self):
        return self.function_test("texttable_full", "write_section_rec")

    def test_figure_title(self):
        return self.function_test("figure_title", "write_t_rec")

    def test_texttable_title(self):
        return self.function_test("texttable_title", "write_section_rec")

    def test_section(self):
        return self.function_test("section", "write_section_rec")

    def test_textwrap(self):
        return self.function_test("textwrap", "write_section_rec")

    def test_slashbreak(self):
        return self.function_test("slashbreak", "write_section_rec")

    def test_abbreviations(self):
        return self.function_test("abbreviations", "write_t_rec")

class WriterRootTest(unittest.TestCase):
    """ Performs tests of full <rfc> + <front> trees against text writer functions """

    def parse(self, path):
        """ Parse a minimal RFC tree and instantiate a writer """
        self.parser = xml2rfc.XmlRfcParser(path, quiet=True, options=default_options, **options_for_xmlrfcparser)
        self.xmlrfc = self.parser.parse()
        self.writer = xml2rfc.PaginatedTextRfcWriter(self.xmlrfc, quiet=True)
        self.writer._format_date()
        self.writer.pre_rendering()

    def set_root_attrs(self, submissionType, category, consensus):
        """ Modify basic attributes on root element for testing """
        self.xmlrfc.getroot().attrib['submissionType'] = submissionType
        self.xmlrfc.getroot().attrib['category'] = category
        self.xmlrfc.getroot().attrib['consensus'] = consensus

    def set_valid(self, validpath):
        """ Set the output to validate against and the path to fail to """
        assert('valid' in validpath)
        fh = open(validpath)
        self.valid = fh.read()
        self.failpath = validpath.replace('valid', 'failed')
        fh.close()

    def header_footer_test(self):
        output = '\n'.join(self.writer._make_footer_and_header(1))
        output = strip_formatting_whitespace(output)
        diff_test(self, self.valid, output, self.failpath, 'txt')

    def top_test(self):
        self.writer.write_top(self.writer._prepare_top_left(), 
                              self.writer._prepare_top_right())
        output = '\n'.join(self.writer.buf)  # Care about initial blank
        output = strip_formatting_whitespace(output)
        diff_test(self, self.valid, output, self.failpath, 'txt')

    def status_test(self):
        self.writer.write_status_section()
        output = '\n'.join(arrstrip(self.writer.buf))  # Don't care about initial blank
        output = strip_formatting_whitespace(output)
        diff_test(self, self.valid, output, self.failpath, 'txt')


class WriterDraftTest(WriterRootTest):
    """ Test Internet-Draft boilerplate"""

    def setUp(self):
        self.parse('tests/input/draft_root.xml')
    
    def test_header_footer(self):
        self.set_valid('tests/valid/header_footer_draft.txt')
        return self.header_footer_test()

    def test_top(self):
        self.set_valid('tests/valid/top_draft.txt')
        return self.top_test()


class WriterRfcTest(WriterRootTest):
    """ Test RFC boilerplate """

    def setUp(self):
        self.parse('tests/input/rfc_root.xml')

    def test_header_footer(self):
        self.set_valid('tests/valid/header_footer_rfc.txt')
        return self.header_footer_test()

    def test_top(self):
        self.set_valid('tests/valid/top_rfc.txt')
        return self.top_test()

    def test_status_ietf_std_yes(self):
        self.set_root_attrs('IETF', 'std', 'yes')
        self.set_valid('tests/valid/status_ietf_std_yes.txt')
        return self.status_test()

    def test_status_ietf_bcp_yes(self):
        self.set_root_attrs('IETF', 'bcp', 'yes')
        self.set_valid('tests/valid/status_ietf_bcp_yes.txt')
        return self.status_test()

    def test_status_ietf_exp_yes(self):
        self.set_root_attrs('IETF', 'exp', 'yes')
        self.set_valid('tests/valid/status_ietf_exp_yes.txt')
        return self.status_test()

    def test_status_ietf_exp_no(self):
        self.set_root_attrs('IETF', 'exp', 'no')
        self.set_valid('tests/valid/status_ietf_exp_no.txt')
        return self.status_test()

    def test_status_ietf_historic_no(self):
        self.set_root_attrs('IETF', 'historic', 'no')
        self.set_valid('tests/valid/status_ietf_historic_no.txt')
        return self.status_test()

    def test_status_ietf_historic_yes(self):
        self.set_root_attrs('IETF', 'historic', 'yes')
        self.set_valid('tests/valid/status_ietf_historic_yes.txt')
        return self.status_test()

    def test_status_ietf_info_yes(self):
        self.set_root_attrs('IETF', 'info', 'yes')
        self.set_valid('tests/valid/status_ietf_info_yes.txt')
        return self.status_test()

    def test_status_ietf_info_no(self):
        self.set_root_attrs('IETF', 'info', 'no')
        self.set_valid('tests/valid/status_ietf_info_no.txt')
        return self.status_test()

    def test_status_iab_info(self):
        self.set_root_attrs('IAB', 'info', 'no')
        self.set_valid('tests/valid/status_iab_info.txt')
        return self.status_test()

    def test_status_iab_historic(self):
        self.set_root_attrs('IAB', 'historic', 'no')
        self.set_valid('tests/valid/status_iab_historic.txt')
        return self.status_test()

    def test_status_iab_exp(self):
        self.set_root_attrs('IAB', 'exp', 'no')
        self.set_valid('tests/valid/status_iab_exp.txt')
        return self.status_test()

    def test_status_irtf_exp_yes(self):
        self.set_root_attrs('IRTF', 'exp', 'yes')
        self.set_valid('tests/valid/status_irtf_exp_yes.txt')
        return self.status_test()

    def test_status_irtf_exp_no(self):
        self.set_root_attrs('IRTF', 'exp', 'no')
        self.set_valid('tests/valid/status_irtf_exp_no.txt')
        return self.status_test()

    def test_status_irtf_exp_nowg(self):
        self.xmlrfc.getroot().find('front/workgroup').text = ''
        self.set_root_attrs('IRTF', 'exp', 'no')
        self.set_valid('tests/valid/status_irtf_exp_nowg.txt')
        return self.status_test()

    def test_status_irtf_historic_yes(self):
        self.set_root_attrs('IRTF', 'historic', 'yes')
        self.set_valid('tests/valid/status_irtf_historic_yes.txt')
        return self.status_test()

    def test_status_irtf_historic_no(self):
        self.set_root_attrs('IRTF', 'historic', 'no')
        self.set_valid('tests/valid/status_irtf_historic_no.txt')
        return self.status_test()

    def test_status_irtf_historic_nowg(self):
        self.xmlrfc.getroot().find('front/workgroup').text = ''
        self.set_root_attrs('IRTF', 'historic', 'no')
        self.set_valid('tests/valid/status_irtf_historic_nowg.txt')
        return self.status_test()

    def test_status_irtf_info_yes(self):
        self.set_root_attrs('IRTF', 'info', 'yes')
        self.set_valid('tests/valid/status_irtf_info_yes.txt')
        return self.status_test()

    def test_status_irtf_info_no(self):
        self.set_root_attrs('IRTF', 'info', 'no')
        self.set_valid('tests/valid/status_irtf_info_no.txt')
        return self.status_test()

    def test_status_irtf_info_nowg(self):
        self.xmlrfc.getroot().find('front/workgroup').text = ''
        self.set_root_attrs('IRTF', 'info', 'no')
        self.set_valid('tests/valid/status_irtf_info_nowg.txt')
        return self.status_test()

    def test_status_independent_info(self):
        self.set_root_attrs('independent', 'info', 'no')
        self.set_valid('tests/valid/status_independent_info.txt')
        return self.status_test()

    def test_status_independent_historic(self):
        self.set_root_attrs('independent', 'historic', 'no')
        self.set_valid('tests/valid/status_independent_historic.txt')
        return self.status_test()

    def test_status_independent_exp(self):
        self.set_root_attrs('independent', 'exp', 'no')
        self.set_valid('tests/valid/status_independent_exp.txt')
        return self.status_test()


@unittest.skipIf(sys.platform.startswith("win"), "Test skipped on Windows OS")
class PdfWriterTests(unittest.TestCase):
    elements_root = None
    elements_pdfxml = None

    @classmethod
    def setUpClass(cls) -> None:
        # Putting this in setUpClass() allows this module to be imported even if this
        # procedure will fail. This improves some error messages and makes debugging
        # a little bit easier. The setUpClass() method is run by unittest during init.
        # This happens only once, avoiding repeated execution of slow operations.
        def _pdfwriter(path):
            """ Parse a minimal RFC tree and instantiate a writer """
            parser = xml2rfc.XmlRfcParser(path, quiet=True, **options_for_xmlrfcparser)
            xmlrfc = parser.parse()
            writer = xml2rfc.writers.pdf.PdfWriter(xmlrfc, quiet=True, )
            return writer

        elements_writer = _pdfwriter('tests/input/elements.xml')
        try:
            elements_pdfdoc = elements_writer.pdf() # has side effects on .root
        except Exception as e:
            print(e)
            raise
        cls.pdf_writer = elements_writer
        cls.elements_root   = elements_writer.root
        cls.elements_pdfxml = xmldoc(None, bytes=elements_pdfdoc)

    def setUp(self):
        xml2rfc.log.quiet = True
        self.pdfxml = copy.deepcopy(self.elements_pdfxml)
        self.root = copy.deepcopy(self.elements_root)

    def test_text_content(self):
        def norm(t):
            return re.sub(r'\s+', ' ', t).strip()
        #
        text = norm('\n'.join( p.text for p in self.pdfxml.xpath('.//Page/text') ))
        for e in self.root.xpath('./middle//*'):
            if e.text and e.text.strip() and e.tag not in xml2rfc.util.unicode.unicode_content_tags and not xml2rfc.util.unicode.is_svg(e):
                t =  norm(e.text.split(None, 1)[0])
                self.assertIn(t, text)

    @unittest.skipIf(sys.platform.startswith("darwin"), "Test skipped on macOS")
    def test_included_fonts(self):
        if xml2rfc.HAVE_WEASYPRINT and xml2rfc.HAVE_PANGO:
            font_families = set([ f.text for f in self.pdfxml.xpath('.//FontFamily') ])
            for script in self.root.get('scripts').split(','):
                family = xml2rfc.util.fonts.get_noto_serif_family_for_script(script)
                self.assertIn(family, font_families, 'Missing font match for %s' % script)

    def test_flatten_unicode_spans(self):
        input_html = '<body><p>f<span class="unicode">o</span>o<span class="unicode">ba</span>r</p></body>'
        output_html = self.pdf_writer.flatten_unicode_spans(input_html)
        self.assertEqual(output_html, '<body><p>foobar</p></body>')

    @unittest.skipIf(sys.platform.startswith("darwin"), "Test skipped on macOS")
    def test_get_serif_fonts(self):
        fonts = self.pdf_writer.get_serif_fonts()
        for font in ['Noto Serif', 'Noto Sans Cherokee', 'Noto Serif CJK SC', 'Noto Serif Hebrew', 'NotoSansSymbols2', 'NotoSansMath']:
            self.assertIn(font, fonts)

    @unittest.skipIf(sys.platform.startswith("darwin"), "Test skipped on macOS")
    def test_get_mono_fonts(self):
        fonts = self.pdf_writer.get_mono_fonts()
        for font in ['Roboto Mono', 'Noto Sans Cherokee', 'Noto Serif CJK SC', 'Noto Serif Hebrew', 'NotoSansSymbols2', 'NotoSansMath']:
            self.assertIn(font, fonts)


class HtmlWriterTest(unittest.TestCase):
    '''HtmlWriter tests'''

    def setUp(self):
        xml2rfc.log.quiet = True
        path = 'tests/input/elements.xml'
        self.parser = xml2rfc.XmlRfcParser(path,
                                           quiet=True,
                                           options=default_options,
                                           **options_for_xmlrfcparser)
        self.xmlrfc = self.parser.parse()
        self.writer = xml2rfc.HtmlWriter(self.xmlrfc, quiet=True)

    def test_get_font_family(self):
        font_families = {
                'serif': 'Noto Serif',
                'sans-serif': 'Noto Sans',
                'monospace': 'Roboto Mono',
                'inherit': 'inherit'}

        for value, font_family in font_families.items():
            self.assertEqual(self.writer.get_font_family(value), font_family)

    def test_set_font_family(self):
        input_svg = lxml.etree.fromstring('''
<svg xmlns="http://www.w3.org/2000/svg">
  <path />
  <g>
    <text>foobar</text>
    <text font-family="serif">serif</text>
    <text font-family="inherit">inherit</text>
    <text font-family="monospace">monospace</text>
    <text font-family="sans-serif">sans-serif'</text>
  </g>
</svg>''')
        expected_svg = lxml.etree.tostring(lxml.etree.fromstring('''
<svg xmlns="http://www.w3.org/2000/svg">
  <path />
  <g>
    <text>foobar</text>
    <text font-family="Noto Serif">serif</text>
    <text font-family="inherit">inherit</text>
    <text font-family="Roboto Mono">monospace</text>
    <text font-family="Noto Sans">sans-serif'</text>
  </g>
</svg>'''))
        result_svg = self.writer.set_font_family(input_svg)
        result = lxml.etree.tostring(result_svg)
        self.assertEqual(result, expected_svg)


class HtmlWriterLangTest(unittest.TestCase):
    """xml:lang in the source is carried through to lang attributes in HTML"""

    template = """<?xml version="1.0" encoding="utf-8"?>
<rfc ipr="trust200902" docName="draft-lang-test-00" category="info" submissionType="IETF" %s version="3">
  <front>
    <title abbrev="Lang" xml:lang="t-title">Language Test</title>
    <author fullname="Jane Doe" initials="J." surname="Doe">
      <organization xml:lang="t-org">Example</organization>
    </author>
    <date year="2026" month="December" day="12"/>
    <abstract><t xml:lang="t-abstract">Abstract text.</t></abstract>
  </front>
  <middle>
    <section anchor="intro" xml:lang="t-section">
      <name xml:lang="t-name">Introduction</name>
      <t xml:lang="t-t">Guten <em xml:lang="t-em">Tag</em></t>
      <t anchor="anch" xml:lang="t-anchored">Anchored</t>
      <t>No language here</t>
      <t>See <xref target="REF"/>.</t>
      <ul><li xml:lang="t-li">one</li></ul>
      <dl><dt xml:lang="t-dt">term</dt><dd xml:lang="t-dd">def</dd></dl>
      <blockquote xml:lang="t-bq">Quote</blockquote>
      <table><thead><tr><th xml:lang="t-th">H</th></tr></thead><tbody><tr><td xml:lang="t-td">D</td></tr></tbody></table>
      <t>Thanks to <contact fullname="A B" xml:lang="t-contact"/> and
         <contact fullname="\u7530\u4e2d" asciiFullname="Tanaka" xml:lang="t-contact-ascii"/>.</t>
    </section>
    <section xml:lang="t-toc-section">
      <name>Section language</name>
      <t>Text</t>
    </section>
    <section>
      <name>Contributors</name>
      <contact fullname="\u7530\u4e2d \u592a\u90ce" asciiFullname="Taro Tanaka" xml:lang="t-c1">
        <organization ascii="Example Corp" xml:lang="t-c1-org">\u682a\u5f0f\u4f1a\u793e\u4f8b</organization>
        <address>
          <postal>
            <extaddr xml:lang="t-c1-extaddr">Bldg 5F</extaddr>
            <street xml:lang="t-c1-street">1-2-3 Marunouchi</street>
            <region xml:lang="t-c1-region">Tokyo</region>
            <code xml:lang="t-c1-code">100-0005</code>
            <country xml:lang="t-c1-country">Japan</country>
          </postal>
          <phone xml:lang="t-c1-phone">+81 3 5555 0100</phone>
          <email xml:lang="t-c1-email">taro@example.com</email>
          <email xml:lang="t-c1-email2">t@example.org</email>
          <uri xml:lang="t-c1-uri">https://example.com/t</uri>
        </address>
      </contact>
      <contact fullname="Plain Person" xml:lang="t-c2">
        <address xml:lang="t-c2-address">
          <postal>
            <postalLine xml:lang="t-c2-line">Somewhere 1</postalLine>
            <postalLine xml:lang="t-c2-line">Nowhere</postalLine>
          </postal>
          <email>plain@example.com</email>
        </address>
      </contact>
      <contact fullname="Mixed Person">
        <address>
          <postal>
            <postalLine xml:lang="t-c3-line">Somewhere 2</postalLine>
            <postalLine>Elsewhere</postalLine>
          </postal>
        </address>
      </contact>
    </section>
  </middle>
  <back>
    <references>
      <name>References</name>
      <reference anchor="REF">
        <front>
          <title xml:lang="t-reftitle">A Ref</title>
          <author fullname="X Y" surname="Y" initials="X." xml:lang="t-refauthor"/>
          <author><organization xml:lang="t-reforg">Org</organization></author>
          <date year="2020"/>
        </front>
      </reference>
    </references>
  </back>
</rfc>
"""
    tags = {
        't-title': 'h1', 't-org': 'div span',  # front page, and authors' addresses
        't-abstract': 'p', 't-section': 'section',
        't-name': 'a a',  # table of contents, and heading
        't-t': 'p', 't-em': 'em', 't-anchored': 'p',
        't-li': 'li', 't-dt': 'dt', 't-dd': 'dd', 't-bq': 'blockquote',
        't-th': 'th', 't-td': 'td',
        # <contact> and <author>, and the elements they can contain
        't-contact': 'span', 't-contact-ascii': 'span',
        't-c1': 'div', 't-c1-org': 'span', 't-c1-extaddr': 'span',
        't-c1-street': 'span', 't-c1-region': 'span', 't-c1-code': 'span',
        't-c1-country': 'span', 't-c1-email': 'a', 't-c1-email2': 'a',
        # repeated in the ascii and non-ascii renderings of the contact
        't-c1-phone': 'a a', 't-c1-uri': 'a a',
        't-c2': 'address', 't-c2-line': 'span', 't-c2-address': 'a',
        't-reftitle': 'span', 't-refauthor': 'span', 't-reforg': 'span',
        't-toc-section': 'a section',  # its entry in the table of contents, and the section
    }

    def html_tree(self, rfc_attrs):
        xml2rfc.log.quiet = True
        with tempfile.NamedTemporaryFile('w', suffix='.xml', encoding='utf-8', delete=False) as f:
            f.write(self.template % rfc_attrs)
        self.addCleanup(os.unlink, f.name)
        parser = xml2rfc.XmlRfcParser(f.name, quiet=True, options=default_options,
                                      **options_for_xmlrfcparser)
        writer = xml2rfc.HtmlWriter(parser.parse(), quiet=True)
        return writer.html_tree()

    def test_root_lang_from_xml_lang(self):
        tree = self.html_tree('xml:lang="fr"')
        self.assertEqual(tree.get('lang'), 'fr')

    def test_root_lang_defaults_to_en(self):
        tree = self.html_tree('')
        self.assertEqual(tree.get('lang'), 'en')

    def test_element_lang(self):
        tree = self.html_tree('xml:lang="fr"')
        for lang, tag in self.tags.items():
            found = tree.xpath('//*[@lang="%s"]' % lang)
            self.assertEqual([e.tag for e in found], tag.split(), 'xml:lang="%s"' % lang)

    def test_lang_not_on_ascii_equivalent(self):
        tree = self.html_tree('')
        for lang in ('t-contact-ascii', 't-c1', 't-c1-org'):
            e = tree.xpath('//*[@lang="%s"]' % lang)[0]
            classes = [e.get('class')] + [a.get('class') for a in e.iterancestors()]
            self.assertIn('non-ascii', classes, lang)
            self.assertNotIn('ascii', classes, lang)

    def test_no_lang_when_address_lines_disagree(self):
        tree = self.html_tree('')
        self.assertEqual(tree.xpath('//*[@lang="t-c3-line"]'), [])

    def test_toc_entry_lang(self):
        # from the <name>, or else from the enclosing <section>
        tree = self.html_tree('tocInclude="true"')
        for lang in ('t-name', 't-toc-section'):
            found = tree.xpath('//div[@id="toc"]//a[@lang="%s"]' % lang)
            self.assertEqual(len(found), 1, lang)
        # but not from the document as a whole
        tree = self.html_tree('tocInclude="true" xml:lang="fr"')
        self.assertEqual(tree.xpath('//div[@id="toc"]//*[@lang]/@lang'), ['t-name', 't-toc-section'])

    def test_no_lang_without_xml_lang(self):
        tree = self.html_tree('')
        p = tree.xpath('//p[text()="No language here"]')[0]
        self.assertIsNone(p.get('lang'))


class PrepToolWriterTest(unittest.TestCase):
    '''PrepToolWriter tests'''

    def setUp(self):
        xml2rfc.log.quiet = True
        path = 'tests/input/elements.xml'
        self.parser = xml2rfc.XmlRfcParser(path,
                                           quiet=True,
                                           options=default_options,
                                           **options_for_xmlrfcparser)
        self.xmlrfc = self.parser.parse()
        self.writer = xml2rfc.PrepToolWriter(self.xmlrfc, quiet=True)

    def test_back_insert_author_address_prepped(self):
        '''Test back_insert_author_address() for a prepped document.'''

        rfc = lxml.etree.fromstring('''
<rfc
    prepTime="2025-10-20T03:47:27"
    number="9280"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <front>
        <author fullname="Jane Doe" anchor="jane" />
    </front>
    <back />
</rfc>''')
        self.writer.root = rfc
        self.writer.prepped = True
        self.writer.back_insert_author_address(self.writer.root, None)

        # doesn't change author addresses section
        self.assertEqual(len(rfc.xpath('./back/section[@anchor="authors-addresses"]/author')), 0)

    def test_back_insert_author_address_existing(self):
        '''Test back_insert_author_address() with existing author addresses section.'''
        rfc = lxml.etree.fromstring('''
<rfc
    prepTime="2025-10-20T03:47:27"
    number="9280"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <front>
        <author fullname="Jane Doe" anchor="jane" />
    </front>
    <back>
        <section anchor="authors-addresses">
            <name>Author's Address</name>
        </section>
    </back>
</rfc>''')
        self.writer.root = rfc
        self.writer.prepped = True
        self.writer.back_insert_author_address(self.writer.root, None)

        # doesn't change author addresses section
        self.assertEqual(len(rfc.xpath('./back/section[@anchor="authors-addresses"]/author')), 0)

    def test_back_insert_author_address_no_anchor(self):
        '''Test back_insert_author_address() without author anchor.'''
        rfc = lxml.etree.fromstring('''
<rfc
    prepTime="2025-10-20T03:47:27"
    number="9280"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <front>
        <author fullname="Jane Doe" />
    </front>
    <back />
</rfc>''')
        self.writer.root = rfc
        self.writer.back_insert_author_address(self.writer.root, None)
        self.assertEqual(len(rfc.xpath('./back/section[@anchor="authors-addresses"]/author')), 1)
        front_author = rfc.xpath('./front/author')[0]
        back_author = rfc.xpath('./back/section[@anchor="authors-addresses"]/author')[0]
        self.assertIsNone(front_author.get('anchor'))
        self.assertIsNone(back_author.get('anchor'))

    def test_back_insert_author_address(self):
        '''Test back_insert_author_address() with author anchor.'''
        rfc = lxml.etree.fromstring('''
<rfc
    number="9280"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <front>
        <author fullname="Jane Doe" anchor="jane" />
    </front>
    <back />
</rfc>''')
        self.writer.root = rfc
        self.writer.back_insert_author_address(self.writer.root, None)
        self.assertEqual(len(rfc.xpath('./back/section[@anchor="authors-addresses"]/author')), 1)
        front_author = rfc.xpath('./front/author')[0]
        back_author = rfc.xpath('./back/section[@anchor="authors-addresses"]/author')[0]
        self.assertIsNone(front_author.get('anchor'))
        self.assertEqual(back_author.get('anchor'), 'jane')

    def test_rfc_check_attribute_values_editorial(self):
        rfc = lxml.etree.fromstring('''
<rfc
    submissionType="editorial"
    category="info">
</rfc>''')
        self.writer.root = rfc

        self.writer.check_attribute_values(rfc, None)
        self.assertEqual(len(self.writer.errors), 0)

    def test_boilerplate_insert_status_of_memo_editorial(self):
        rfc = lxml.etree.fromstring('''
<rfc
    number="9280"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
</rfc>''')
        self.writer.options.rfc = True
        self.writer.root = rfc
        self.writer.rfcnumber = 9280

        self.writer.boilerplate_insert_status_of_memo(rfc, rfc)
        self.assertEqual(len(self.writer.errors), 0)
        self.assertEqual(len(rfc.xpath('./section/name[text()="Status of This Memo"]')), 1)
        paras = rfc.xpath('./section/t')
        boilerplate_text = boilerplate_rfc_status_of_memo['editorial']['info']['n/a']
        self.assertEqual(len(paras), len(boilerplate_text))
        index = 0
        for boilerplate in boilerplate_text[-1]:
            for line in boilerplate.split('\n')[1:-1]:
                self.assertIn(line.strip(), paras[index].text)
            index += 1

        # test eref element
        target = 'https://www.rfc-editor.org/info/rfc9280'
        self.assertEqual(target, rfc.xpath('./section/t/eref')[0].get('target'))


class UnPrepWriterTest(unittest.TestCase):
    '''UnPrepWriter tests'''

    def setUp(self):
        xml2rfc.log.quiet = True
        path = 'tests/input/rfc9001.canonical.xml'
        self.parser = xml2rfc.XmlRfcParser(path,
                                           quiet=True,
                                           options=default_options,
                                           **options_for_xmlrfcparser)
        self.xmlrfc = self.parser.parse()
        self.writer = xml2rfc.UnPrepWriter(self.xmlrfc, quiet=True)

    def test_li_derivedcounter(self):
        xml = lxml.etree.fromstring('<li derivedCounter="a.">A</li>')
        self.writer.root = xml

        self.writer.attribute_li_derivedcounter(xml, None)
        self.assertEqual(len(xml.xpath('@derivedCounter')), 0)

    def test_reference_derivedanchor(self):
        xml = lxml.etree.fromstring('<reference derivedAnchor="foobar" />')
        self.writer.root = xml

        self.writer.attribute_reference_derivedanchor(xml, None)
        self.assertEqual(len(xml.xpath('@derivedAnchor')), 0)

    def test_referencegroup_derivedanchor(self):
        xml = lxml.etree.fromstring('<referencegroup derivedAnchor="foobar" />')
        self.writer.root = xml

        self.writer.attribute_referencegroup_derivedanchor(xml, None)
        self.assertEqual(len(xml.xpath('@derivedAnchor')), 0)


class TextWriterTest(unittest.TestCase):
    '''TextWriter tests'''

    def setUp(self):
        xml2rfc.log.quiet = True
        path = 'tests/input/elements.xml'
        self.parser = xml2rfc.XmlRfcParser(path,
                                           quiet=True,
                                           options=default_options,
                                           **options_for_xmlrfcparser)
        self.xmlrfc = self.parser.parse()
        self.writer = xml2rfc.TextWriter(self.xmlrfc, quiet=True)

    def test_render_reference(self):
        # test annotations
        reference = '''
<references>
  <reference anchor="REFTEST">
    <front>
      <title>Reference Test</title>
      <author initials="J." surname="Doe" fullname="Jane Doe">
        <organization>ACMI Corp.</organization>
      </author>
      <date month="February" year="2024"/>
    </front>
    <annotation>{annotation}</annotation>
  </reference>
</references>'''
        self.writer.refname_mapping['REFTEST'] = 'REFTEST'

        # single line annotation
        annotation = 'foobar'
        references = lxml.etree.fromstring(reference.format(annotation=annotation))
        lines = self.writer.render_reference(references.getchildren()[0], width=60)
        self.assertEqual(len(lines), 1)
        self.assertIn(annotation, lines[0].text)

        # multi line annotation
        annotation = '''Lorem ipsum dolor sit amet, consectetuer adipiscing elit. Aenean commodo ligula eget dolor. Aenean massa.
               Cum sociis natoque penatibus et magnis dis parturient montes, nascetur ridiculus mus. Donec quam felis, ultricies nec, pellentesque eu, pretium quis, sem. Nulla consequat massa quis enim.'''
        references = lxml.etree.fromstring(reference.format(annotation=annotation))
        lines = self.writer.render_reference(references.getchildren()[0], width=60)
        self.assertGreater(len(lines), 1)
        self.assertIn(annotation[:5], lines[0].text)

        # single line annotation (larger than width and smaller than MAX_WIDTH)
        annotation = 'Lorem ipsum dolor sit amet, consectetuer adipiscing elit. Aenean commo'
        references = lxml.etree.fromstring(reference.format(annotation=annotation))
        lines = self.writer.render_reference(references.getchildren()[0], width=len(annotation)-5)
        self.assertGreater(MAX_WIDTH, len(annotation))
        self.assertGreater(len(lines), 1)
        self.assertIn(annotation[:5], lines[0].text)

        # annotation with URL
        url = 'https://example.org'
        annotation = f'Example: <eref target="{url}" />'
        references = lxml.etree.fromstring(reference.format(annotation=annotation))
        lines = self.writer.render_reference(references.getchildren()[0], width=60)
        self.assertEqual(len(lines), 2)
        self.assertIn(url, lines[1].text)

    def test_render_reference_long_url_with_underscores(self):
        url = 'http://example.org/pdf/xerox/ethernet_3mb/Practical_Considerations_in_Ethernet_Local_Network_Design_Feb1980.pdf'
        reference = f'''
<references>
  <reference anchor="REFTEST" target="{url}">
    <front>
      <title>Practical Considerations in Ethernet Local Network Design</title>
      <author initials="R." surname="Crane" fullname="Ronald Crane"/>
      <date month="February" year="1980"/>
    </front>
  </reference>
</references>'''
        self.writer.refname_mapping['REFTEST'] = 'REFTEST'
        references = lxml.etree.fromstring(reference)
        width = MAX_WIDTH - 3
        lines = self.writer.render_reference(references.getchildren()[0], width=width)
        for line in lines:
            self.assertLessEqual(len(line.text), width)
        # the URL survives wrapping: rejoining the lines gives it back unchanged
        text = ''.join(line.text.strip() for line in lines)
        self.assertIn(f'<{url}>', text)
        # every line break inside the URL comes right after an underscore or a slash
        start = next(i for i, line in enumerate(lines) if f'<{url[:10]}' in line.text)
        end = next(i for i, line in enumerate(lines) if '.pdf>' in line.text)
        self.assertGreater(end, start)
        for line in lines[start:end]:
            self.assertRegex(line.text.rstrip(), r'[_/]$')

    def test_render_artwork_svg_only(self):
        artwork_str = '''
<artwork type="svg">
    <svg xmlns="http://www.w3.org/2000/svg">
      <text x="10" y="15">foobar</text>
    </svg>
</artwork>'''
        artwork = lxml.etree.fromstring(artwork_str)

        # for RFC
        self.writer.root = lxml.etree.fromstring(f'<rfc number="1234"></rfc>')
        self.writer.options.rfc = True
        self.writer.rfcnumber = 1234
        lines = self.writer.render_artwork(artwork, width=60)
        text = ''.join(line.text for line in lines)
        self.assertIn("Artwork only available as SVG", text)
        self.assertIn(default_options.rfc_html_archive_url, text)
        self.assertIn('rfc1234.html', text)

        # for Draft
        self.writer.options.rfc = None
        lines = self.writer.render_artwork(artwork, width=60)
        text = ' '.join(line.text for line in lines)
        self.assertIn("Artwork only available as SVG", text)
        self.assertIn(default_options.id_html_archive_url, text)
        self.assertIn(".html", text)

    def test_render_artwork_binary_art_only(self):
        artwork_str = '<artwork type="binary-art" src="foot.bin" />'
        artwork = lxml.etree.fromstring(artwork_str)

        # for RFC
        self.writer.root = lxml.etree.fromstring(f'<rfc number="1234"></rfc>')
        self.writer.options.rfc = True
        self.writer.rfcnumber = 1234
        lines = self.writer.render_artwork(artwork, width=60)
        text = ''.join(line.text for line in lines)
        self.assertIn("Artwork only available as BINARY-ART", text)
        self.assertIn(default_options.rfc_html_archive_url, text)
        self.assertIn('rfc1234.html', text)

        # for Draft
        self.writer.options.rfc = None
        lines = self.writer.render_artwork(artwork, width=60)
        text = ' '.join(line.text for line in lines)
        self.assertIn("Artwork only available as BINARY-ART", text)
        self.assertIn(default_options.id_html_archive_url, text)
        self.assertIn(".html", text)

    def test_render_artwork_non_ascii_unknown(self):
        artwork_str = '<artwork src="foot.bin" />'
        artwork = lxml.etree.fromstring(artwork_str)

        # for RFC
        self.writer.root = lxml.etree.fromstring(f'<rfc number="1234"></rfc>')
        self.writer.options.rfc = True
        self.writer.rfcnumber = 1234
        lines = self.writer.render_artwork(artwork, width=60)
        text = ''.join(line.text for line in lines)
        self.assertIn("Artwork only available as (unknown type)", text)
        self.assertIn(default_options.rfc_html_archive_url, text)
        self.assertIn('rfc1234.html', text)

        # for Draft
        self.writer.options.rfc = None
        lines = self.writer.render_artwork(artwork, width=60)
        text = ' '.join(line.text for line in lines)
        self.assertIn("Artwork only available as (unknown type)", text)
        self.assertIn(default_options.id_html_archive_url, text)
        self.assertIn(".html", text)


class BaseV3WriterTest(unittest.TestCase):
    '''BaseV3Writer tests'''

    def setUp(self):
        xml2rfc.log.quiet = True
        path = 'tests/input/elements.xml'
        self.parser = xml2rfc.XmlRfcParser(path,
                                           quiet=True,
                                           options=default_options,
                                           **options_for_xmlrfcparser)
        self.xmlrfc = self.parser.parse()
        self.writer = BaseV3Writer(self.xmlrfc, quiet=True)

    def test_validate_draft_name(self):
        # Valid documents
        valid_docs = []
        valid_docs.append(lxml.etree.fromstring('''
<rfc
    number="9280"
    docName = "draft-ietf-foo-bar-23"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <link href="https://datatracker.ietf.org/doc/draft-ietf-foo-bar-23" rel="prev"/>
    <front>
        <seriesInfo name="RFC" value="9280" stream="IETF" />
    </front>
</rfc>'''))
        valid_docs.append(lxml.etree.fromstring('''
<rfc
    docName = "draft-ietf-foo-bar-23"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <front>
        <seriesInfo name="Internet-Draft" value="draft-ietf-foo-bar-23" />
    </front>
</rfc>'''))
        valid_docs.append(lxml.etree.fromstring('''
<rfc
    docName = "draft-ietf-foo-bar-23"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <front>
    </front>
</rfc>'''))
        valid_docs.append(lxml.etree.fromstring('''
<rfc
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <front>
        <seriesInfo name="Internet-Draft" value="draft-ietf-foo-bar-23" />
    </front>
</rfc>'''))
        for valid_doc in valid_docs:
            self.writer.root = valid_doc
            self.assertTrue(self.writer.validate_draft_name())

        # Invalid document
        invalid_doc = lxml.etree.fromstring('''
<rfc
    docName = "draft-ietf-foo-bar-23"
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <front>
        <seriesInfo name="Internet-Draft" value="draft-ietf-foo-bar-3" />
    </front>
</rfc>''')
        self.writer.root = invalid_doc
        with self.assertRaises(RfcWriterError):
            self.writer.validate_draft_name()

    def test_get_relavent_pis_root(self):
        xml = lxml.etree.fromstring(
            """
<rfc
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <?v3xml2rfc table_borders="light" ?>
    <front>
        <section>
          <table>
            <thead>
              <tr>
                <th>Column 1</th>
                <th>Column 2</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>Value 1</td>
                <td>Value 2</td>
              </tr>
            </tbody>
          </table>
        </section>
    </front>
</rfc>"""
        )
        self.writer.root = xml
        table = self.writer.root.xpath("//table")[0]
        self.assertEqual(self.writer.get_relevant_pi(table, "table_borders"), "light")

    def test_get_relavent_pis_before(self):
        xml = lxml.etree.fromstring(
            """
<rfc
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <?v3xml2rfc table_borders="light" ?>
    <front>
        <section>
        <?v3xml2rfc table_borders="full" ?>
          <table>
            <thead>
              <tr>
                <th>Column 1</th>
                <th>Column 2</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>Value 1</td>
                <td>Value 2</td>
              </tr>
            </tbody>
          </table>
        </section>
    </front>
</rfc>"""
        )
        self.writer.root = xml
        table = self.writer.root.xpath("//table")[0]
        self.assertEqual(self.writer.get_relevant_pi(table, "table_borders"), "full")

    def test_get_relavent_pis_inside(self):
        xml = lxml.etree.fromstring(
            """
<rfc
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <?v3xml2rfc table_borders="light" ?>
    <front>
        <section>
        <?v3xml2rfc table_borders="full" ?>
          <table>
            <?v3xml2rfc table_borders="min" ?>
            <thead>
              <tr>
                <th>Column 1</th>
                <th>Column 2</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>Value 1</td>
                <td>Value 2</td>
              </tr>
            </tbody>
          </table>
        </section>
    </front>
</rfc>"""
        )
        self.writer.root = xml
        table = self.writer.root.xpath("//table")[0]
        self.assertEqual(self.writer.get_relevant_pi(table, "table_borders"), "min")

    def test_get_relavent_pis_siblings(self):
        xml = lxml.etree.fromstring(
            """
<rfc
    ipr="trust200902"
    submissionType="editorial"
    category="info">
    <?v3xml2rfc table_borders="light" ?>
    <front>
        <section>
          <?v3xml2rfc table_borders="full" ?>
          <table>
            <thead>
              <tr>
                <th>Column 1</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>Value 1</td>
              </tr>
            </tbody>
          </table>
          <?v3xml2rfc table_borders="min" ?>
          <table>
            <thead>
              <tr>
                <th>Column 2</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>Value 2</td>
              </tr>
            </tbody>
          </table>
        </section>
    </front>
</rfc>"""
        )
        self.writer.root = xml
        table_1 = self.writer.root.xpath("//table")[0]
        self.assertEqual(self.writer.get_relevant_pi(table_1, "table_borders"), "full")
        table_2 = self.writer.root.xpath("//table")[1]
        self.assertEqual(self.writer.get_relevant_pi(table_2, "table_borders"), "min")


class DatatrackerToBibConverterTest(unittest.TestCase):
    """DatatrackerToBibConverter tests"""

    def setUp(self):
        xml2rfc.log.quiet = True
        path = "tests/input/elements.xml"
        self.parser = xml2rfc.XmlRfcParser(path,
                                           quiet=True,
                                           options=default_options,
                                           **options_for_xmlrfcparser)
        self.xmlrfc = self.parser.parse()
        self.writer = xml2rfc.DatatrackerToBibConverter(self.xmlrfc, quiet=True)

    def test_convert(self):
        reference_a = "reference.I-D.ietf-sipcore-multiple-reasons.xml"
        reference_b = "reference.I-D.draft-ietf-sipcore-multiple-reasons-01.xml"
        rfc = lxml.etree.fromstring(f"""
<rfc xmlns:xi="http://www.w3.org/2001/XInclude">
    <xi:include href="https://datatracker.ietf.org/doc/bibxml3/{reference_a}"/>
    <xi:include href="https://datatracker.ietf.org/doc/bibxml3/{reference_b}"/>
</rfc>""")
        self.writer.root = rfc
        self.writer.convert_xincludes()

        ns = {"xi": b"http://www.w3.org/2001/XInclude"}
        xincludes = self.writer.root.xpath("//xi:include", namespaces=ns)

        # reference without revision
        self.assertEqual(xincludes[0].get("href"), f"https://bib.ietf.org/public/rfc/bibxml-ids/{reference_a}")

        # reference with revision
        self.assertEqual(xincludes[1].get("href"), f"https://bib.ietf.org/public/rfc/bibxml-ids/{reference_b}")


class FileAccessTest(unittest.TestCase):
    def setUp(self):
        self.options = copy.deepcopy(default_options)

    def test_allow_access_false(self):
        self.options.allow_local_file_access = False
        with self.assertRaises(FileAccessError) as e:
            can_access(self.options, "/foo/bar", "/bar")
            self.assertIn("Can not access local file" in e.exception)

    def test_has_meta_chars(self):
        self.options.allow_local_file_access = True
        for char in "[><*[`$|;&(#]":
            with self.assertRaises(FileAccessError) as e:
                can_access(self.options, "/foo/bar", f"/bar{char}")
                self.assertIn("Found disallowed shell meta-characters" in e.exception)

    def test_not_within_src_dir(self):
        self.options.allow_local_file_access = True
        with self.assertRaises(FileAccessError) as e:
            can_access(self.options, "/foo/bar", "/etc/passwd")
            self.assertIn("Expected a file located beside or below the .xml source" in e.exception)

    def test_non_existent_file(self):
        self.options.allow_local_file_access = True
        with self.assertRaises(FileAccessError) as e:
            can_access(self.options, "test.py", "foobar.foobar")
            self.assertIn("no such file exists" in e.exception)

    def test_allowed_access(self):
        self.options.allow_local_file_access = True
        self.assertTrue(can_access(self.options, "test.py", "test.py"))

    def test_allowed_access_template(self):
        self.options.allow_local_file_access = False
        self.assertTrue(can_access(self.options,
                                   source="test.py",
                                   path="rfc2629-xhtml.ent",
                                   access_templates=True))


class StripLinkAttachmentsTest(unittest.TestCase):
    def setUp(self):
        self.options = copy.deepcopy(default_options)

    def test_strips_attachement(self):
        self.options.allow_local_file_access = False
        xml_tree = lxml.etree.fromstring("""
<rfc>
    <link rel="item" href="urn:issn:0000-0000" />
    <link rel="attachment" href="/etc/passwd" />
    <link rel="describedBy" href="doi:00.00000/rfc0000" />
    <link rel="prev" href="https://www.ietf.org/archive/id/draft-ietf-empire-death-star-00.txt" />
    <link rel="attachment" href="/home/vader/ds-1/schematics" />
    <link rel="alternate" href="https://www.ietf.org/ds-1" />
</rfc>""")

        strip_link_attachments(xml_tree)

        # keeps non rel="attachment" elements
        for rel in ["item", "describedBy", "prev", "alternate"]:
            links = xml_tree.xpath(f'//link[@rel="{rel}"]')
            self.assertEqual(len(links), 1)

        # strip rel="attachment"
        attachments = xml_tree.xpath('//link[@rel="attachment"]')
        self.assertEqual(len(attachments), 0)
        xml_str = lxml.etree.tostring(xml_tree).decode()
        self.assertNotIn("attachment", xml_str)
        self.assertNotIn("/etc/passwd", xml_str)
        self.assertNotIn("/home/vader/ds-1/schematics", xml_str)


class TextWrapperTest(unittest.TestCase):
    '''TextWrapper tests'''

    def setUp(self):
        self.wrapper = xml2rfc.utils.TextWrapper(width=40, break_long_words=False)

    def test_wrap_long_word_on_underscores(self):
        text = 'see <http://example.com/a_very_long_file_name_that_does_not_fit_on_one_line.pdf>'
        lines = self.wrapper.wrap(text)
        self.assertEqual(lines, [
            'see <http://example.com/a_very_long_',
            'file_name_that_does_not_fit_on_one_',
            'line.pdf>',
        ])

    def test_wrap_does_not_split_short_words_on_underscores(self):
        # max_word_len fits on the next line, so it moves there whole
        lines = self.wrapper.wrap('the configuration variable is max_word_len')
        self.assertEqual(lines, [
            'the configuration variable is',
            'max_word_len',
        ])

    def test_wrap_long_word_without_underscores(self):
        word = 'x' * 50
        lines = self.wrapper.wrap(f'a {word} b')
        self.assertEqual(lines, ['a', word, 'b'])


if __name__ == '__main__':
    unittest.main()
