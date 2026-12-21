"""Unit tests for the Memic client."""

import json
import os
import tempfile
from unittest.mock import patch

import pytest
import responses

from memic import (
    APIError,
    AuthenticationError,
    File,
    FileStatus,
    Memic,
    MetadataFilters,
    NotFoundError,
    PageRange,
    Prompt,
    PromptVariableMissingError,
    SearchResults,
)


@pytest.fixture
def api_key() -> str:
    return "mk_test_key_123"


@pytest.fixture
def base_url() -> str:
    return "https://api.memic.ai"


@pytest.fixture
def org_id() -> str:
    return "org-123-456"


@pytest.fixture
def project_id() -> str:
    return "proj-789-abc"


@pytest.fixture
def file_id() -> str:
    return "file-def-456"


@pytest.fixture
def client(api_key: str, base_url: str) -> Memic:
    """Create a Memic client (context is lazy-fetched, no mock needed at init)."""
    return Memic(api_key=api_key, base_url=base_url)


class TestClientInit:
    """Tests for client initialization."""

    def test_init_with_api_key(self, api_key: str) -> None:
        """Client initializes with provided API key."""
        client = Memic(api_key=api_key)
        assert client.api_key == api_key

    def test_init_from_env_var(self, api_key: str) -> None:
        """Client reads API key from environment variable."""
        with patch.dict(os.environ, {"MEMIC_API_KEY": api_key}):
            client = Memic()
            assert client.api_key == api_key

    def test_init_without_api_key_raises(self) -> None:
        """Client raises AuthenticationError without API key."""
        with patch.dict(os.environ, {}, clear=True):
            # Remove any existing MEMIC_API_KEY
            os.environ.pop("MEMIC_API_KEY", None)
            with pytest.raises(AuthenticationError, match="No API key provided"):
                Memic()

    def test_init_with_custom_base_url(self, api_key: str) -> None:
        """Client uses custom base URL."""
        custom_url = "https://custom.api.com"
        client = Memic(api_key=api_key, base_url=custom_url)
        assert client.base_url == custom_url

    def test_init_strips_trailing_slash(self, api_key: str) -> None:
        """Client strips trailing slash from base URL."""
        client = Memic(api_key=api_key, base_url="https://api.com/")
        assert client.base_url == "https://api.com"


class TestOrgIdFetch:
    """Tests for org_id auto-discovery."""

    @responses.activate
    def test_org_id_fetched_on_first_access(
        self, api_key: str, base_url: str, org_id: str
    ) -> None:
        """org_id is fetched from API on first access."""
        responses.add(
            responses.GET,
            f"{base_url}/me",
            json={"organization_id": org_id, "organization_name": "Test Org"},
            status=200,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        assert client._org_id is None  # Not fetched yet
        assert client.org_id == org_id  # Fetched on access
        assert client._org_id == org_id  # Cached

    @responses.activate
    def test_org_id_cached(self, api_key: str, base_url: str, org_id: str) -> None:
        """org_id is cached after first fetch."""
        responses.add(
            responses.GET,
            f"{base_url}/me",
            json={"organization_id": org_id},
            status=200,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        _ = client.org_id
        _ = client.org_id  # Second access

        # Only one request should be made
        assert len(responses.calls) == 1


class TestListProjects:
    """Tests for list_projects method."""

    @responses.activate
    def test_list_projects_success(
        self, api_key: str, base_url: str, org_id: str
    ) -> None:
        """list_projects returns list of Project objects."""
        responses.add(
            responses.GET,
            f"{base_url}/projects",
            json=[
                {"id": "proj-1", "name": "Project 1", "organization_id": org_id, "is_active": True},
                {"id": "proj-2", "name": "Project 2", "organization_id": org_id, "is_active": True},
            ],
            status=200,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        projects = client.list_projects()

        assert len(projects) == 2
        assert projects[0].id == "proj-1"
        assert projects[0].name == "Project 1"


class TestUploadFile:
    """Tests for upload_file method."""

    @responses.activate
    def test_upload_file_success(
        self, api_key: str, base_url: str, project_id: str, file_id: str
    ) -> None:
        """upload_file completes 3-step flow."""
        # Setup mocks
        responses.add(
            responses.POST,
            f"{base_url}/files/init",
            json={
                "file_id": file_id,
                "upload_url": "https://storage.example.com/upload",
                "expires_in": 3600,
            },
            status=201,
        )
        responses.add(
            responses.PUT,
            "https://storage.example.com/upload",
            status=200,
        )
        responses.add(
            responses.POST,
            f"{base_url}/files/{file_id}/confirm",
            json={
                "id": file_id,
                "name": "test.pdf",
                "original_filename": "test.pdf",
                "size": 1024,
                "mime_type": "application/pdf",
                "project_id": project_id,
                "status": "ready",
            },
            status=200,
        )

        # Create temp file
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            f.write(b"test content")
            temp_path = f.name

        try:
            client = Memic(api_key=api_key, base_url=base_url)
            file = client.upload_file(
                file_path=temp_path,
                wait_for_ready=False,
            )

            assert file.id == file_id
            assert file.status == FileStatus.READY
        finally:
            os.unlink(temp_path)

    def test_upload_file_not_found(self, api_key: str) -> None:
        """upload_file raises FileNotFoundError for missing file."""
        client = Memic(api_key=api_key)

        with pytest.raises(FileNotFoundError, match="File not found"):
            client.upload_file(
                file_path="/nonexistent/file.pdf",
            )


class TestGetFileStatus:
    """Tests for get_file_status method."""

    @responses.activate
    def test_get_file_status_success(
        self, api_key: str, base_url: str, project_id: str, file_id: str
    ) -> None:
        """get_file_status returns File object."""
        responses.add(
            responses.GET,
            f"{base_url}/files/{file_id}/status",
            json={
                "id": file_id,
                "name": "test.pdf",
                "original_filename": "test.pdf",
                "size": 1024,
                "mime_type": "application/pdf",
                "project_id": project_id,
                "status": "parsing_started",
                "total_chunks": 5,
            },
            status=200,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        file = client.get_file_status(file_id)

        assert file.id == file_id
        assert file.status == FileStatus.PARSING_STARTED
        assert file.status.is_processing is True
        assert file.status.is_failed is False


class TestSearch:
    """Tests for search method."""

    @responses.activate
    def test_search_basic(
        self, api_key: str, base_url: str, project_id: str
    ) -> None:
        """search returns SearchResults with matching chunks."""
        responses.add(
            responses.POST,
            f"{base_url}/search",
            json={
                "query": "test query",
                "results": {
                    "semantic": [
                        {
                            "chunk_id": "chunk-1",
                            "file_id": "file-1",
                            "file_name": "doc.pdf",
                            "content": "This is the matching content",
                            "score": 0.95,
                            "chunk_index": 0,
                            "page_number": 1,
                        },
                        {
                            "chunk_id": "chunk-2",
                            "file_id": "file-1",
                            "file_name": "doc.pdf",
                            "content": "Another match",
                            "score": 0.85,
                            "chunk_index": 1,
                            "page_number": 2,
                        },
                    ],
                },
                "total_results": 2,
                "search_time_ms": 125.5,
            },
            status=200,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        results = client.search(query="test query", project_id=project_id)

        assert isinstance(results, SearchResults)
        assert len(results) == 2
        assert results.total_results == 2
        assert results.search_time_ms == 125.5
        assert results[0].score == 0.95
        assert results[0].content == "This is the matching content"

    @responses.activate
    def test_search_with_filters(
        self, api_key: str, base_url: str
    ) -> None:
        """search passes metadata filters correctly."""
        responses.add(
            responses.POST,
            f"{base_url}/search",
            json={"query": "test", "results": {"semantic": []}, "total_results": 0, "search_time_ms": 50.0},
            status=200,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        filters = MetadataFilters(
            reference_id="TG_G1_Math",
            page_range=PageRange(gte=1, lte=50),
        )
        client.search(query="test", filters=filters)

        # Check request body
        request_body = responses.calls[-1].request.body
        assert b"TG_G1_Math" in request_body
        assert b"metadata_filters" in request_body

    @responses.activate
    def test_search_iterable(
        self, api_key: str, base_url: str
    ) -> None:
        """SearchResults is iterable."""
        responses.add(
            responses.POST,
            f"{base_url}/search",
            json={
                "query": "test",
                "results": {
                    "semantic": [
                        {"chunk_id": "1", "file_id": "f1", "file_name": "a.pdf", "content": "A", "score": 0.9},
                        {"chunk_id": "2", "file_id": "f2", "file_name": "b.pdf", "content": "B", "score": 0.8},
                    ],
                },
                "total_results": 2,
                "search_time_ms": 50.0,
            },
            status=200,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        results = client.search(query="test")

        # Test iteration
        contents = [r.content for r in results]
        assert contents == ["A", "B"]


class TestExceptionHandling:
    """Tests for exception handling."""

    @responses.activate
    def test_authentication_error_401(self, api_key: str, base_url: str) -> None:
        """401 response raises AuthenticationError."""
        responses.add(
            responses.GET,
            f"{base_url}/me",
            json={"detail": "Invalid API key"},
            status=401,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        with pytest.raises(AuthenticationError, match="Invalid API key"):
            _ = client.org_id

    @responses.activate
    def test_authentication_error_403(self, api_key: str, base_url: str) -> None:
        """403 response raises AuthenticationError."""
        responses.add(
            responses.GET,
            f"{base_url}/me",
            json={"detail": "Access denied"},
            status=403,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        with pytest.raises(AuthenticationError, match="Access denied"):
            _ = client.org_id

    @responses.activate
    def test_not_found_error(
        self, api_key: str, base_url: str
    ) -> None:
        """404 response raises NotFoundError."""
        responses.add(
            responses.GET,
            f"{base_url}/files/nonexistent/status",
            json={"detail": "File not found"},
            status=404,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        with pytest.raises(NotFoundError, match="File not found"):
            client.get_file_status("nonexistent")

    @responses.activate
    def test_api_error(self, api_key: str, base_url: str) -> None:
        """500 response raises APIError."""
        responses.add(
            responses.GET,
            f"{base_url}/me",
            json={"detail": "Internal server error"},
            status=500,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        with pytest.raises(APIError) as exc_info:
            _ = client.org_id

        assert exc_info.value.status_code == 500


class TestFileStatus:
    """Tests for FileStatus enum."""

    def test_is_failed_true(self) -> None:
        """is_failed returns True for failed statuses."""
        assert FileStatus.UPLOAD_FAILED.is_failed is True
        assert FileStatus.CONVERSION_FAILED.is_failed is True
        assert FileStatus.PARSING_FAILED.is_failed is True
        assert FileStatus.EMBEDDING_FAILED.is_failed is True

    def test_is_failed_false(self) -> None:
        """is_failed returns False for non-failed statuses."""
        assert FileStatus.UPLOADING.is_failed is False
        assert FileStatus.READY.is_failed is False
        assert FileStatus.PARSING_STARTED.is_failed is False

    def test_is_processing_true(self) -> None:
        """is_processing returns True for processing statuses."""
        assert FileStatus.UPLOADING.is_processing is True
        assert FileStatus.PARSING_STARTED.is_processing is True
        assert FileStatus.EMBEDDING_STARTED.is_processing is True

    def test_is_processing_false(self) -> None:
        """is_processing returns False for terminal statuses."""
        assert FileStatus.READY.is_processing is False
        assert FileStatus.UPLOAD_FAILED.is_processing is False


class TestMetadataFilters:
    """Tests for MetadataFilters."""

    def test_to_api_format_empty(self) -> None:
        """Empty filters produce empty dict."""
        filters = MetadataFilters()
        assert filters.to_api_format() == {}

    def test_to_api_format_with_values(self) -> None:
        """Filters are correctly converted to API format."""
        filters = MetadataFilters(
            reference_id="TG_G1_Math",
            page_range=PageRange(gte=1, lte=50),
            category="education",
        )
        result = filters.to_api_format()

        assert result["reference_id"] == "TG_G1_Math"
        assert result["page_range"] == {"gte": 1, "lte": 50}
        assert result["category"] == "education"


class TestGetPrompt:
    """Tests for the get_prompt method and Prompt.render helper."""

    @responses.activate
    def test_get_prompt_success(self, api_key: str, base_url: str) -> None:
        """get_prompt returns a Prompt object parsed from the API response."""
        responses.add(
            responses.GET,
            f"{base_url}/prompts/summarizer",
            json={
                "name": "summarizer",
                "body": "Summarize {{topic}} in {{lang}}",
                "variables": ["topic", "lang"],
                "version_number": 3,
                "updated_at": "2026-04-11T10:00:00Z",
            },
            status=200,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        prompt = client.get_prompt("summarizer")

        assert isinstance(prompt, Prompt)
        assert prompt.name == "summarizer"
        assert prompt.body == "Summarize {{topic}} in {{lang}}"
        assert prompt.variables == ["topic", "lang"]
        assert prompt.version_number == 3

    @responses.activate
    def test_get_prompt_not_found(self, api_key: str, base_url: str) -> None:
        """get_prompt raises NotFoundError when the prompt doesn't exist."""
        responses.add(
            responses.GET,
            f"{base_url}/prompts/missing",
            json={"detail": "Prompt 'missing' not found"},
            status=404,
        )

        client = Memic(api_key=api_key, base_url=base_url)
        with pytest.raises(NotFoundError):
            client.get_prompt("missing")

    def test_prompt_render_with_kwargs(self) -> None:
        """render substitutes {{variable}} using keyword arguments."""
        prompt = Prompt(
            name="summarizer",
            body="Summarize {{topic}} in {{lang}}",
            variables=["topic", "lang"],
            version_number=1,
        )
        rendered = prompt.render(topic="Memic", lang="en")
        assert rendered == "Summarize Memic in en"

    def test_prompt_render_order_independent(self) -> None:
        """Variables are matched by name, so kwarg order doesn't matter."""
        prompt = Prompt(
            name="t",
            body="{{a}}-{{b}}-{{c}}",
            variables=["a", "b", "c"],
            version_number=1,
        )
        assert prompt.render(c="3", a="1", b="2") == "1-2-3"

    def test_prompt_render_coerces_values_to_str(self) -> None:
        """Non-string values are converted to str."""
        prompt = Prompt(
            name="t", body="count={{n}}", variables=["n"], version_number=1
        )
        assert prompt.render(n=42) == "count=42"

    def test_prompt_render_raises_on_missing(self) -> None:
        """Strict render raises PromptVariableMissingError for unknown variables."""
        prompt = Prompt(
            name="t",
            body="hi {{name}}",
            variables=["name"],
            version_number=1,
        )
        with pytest.raises(PromptVariableMissingError) as exc_info:
            prompt.render()
        assert exc_info.value.variable == "name"

    def test_prompt_render_safe_leaves_unknown_placeholders(self) -> None:
        """render_safe preserves unknown {{variable}} placeholders."""
        prompt = Prompt(
            name="t",
            body="hi {{name}}, bye {{other}}",
            variables=["name", "other"],
            version_number=1,
        )
        assert prompt.render_safe(name="Alice") == "hi Alice, bye {{other}}"

    def test_prompt_render_dict_splat(self) -> None:
        """Callers can splat a dict into render()."""
        prompt = Prompt(
            name="t",
            body="Summarize {{topic}} in {{lang}}",
            variables=["topic", "lang"],
            version_number=1,
        )
        values = {"topic": "Memic", "lang": "en"}
        assert prompt.render(**values) == "Summarize Memic in en"


class TestChat:
    """Tests for chat method."""

    @responses.activate
    def test_chat_returns_answer_and_citations(self, client: Memic, base_url: str) -> None:
        """chat posts the question and parses answer, citations and routing."""
        responses.add(
            responses.POST,
            f"{base_url}/chat",
            json={
                "question": "Who manages the warehouse?",
                "answer": "Ilsa Moravec [Source 1].",
                "citations": [{
                    "chunk_id": "c1", "file_id": "f1", "file_name": "memo.docx",
                    "chunk_index": 0, "page_number": 1, "content_snippet": "Its manager is Ilsa", "score": 0.71,
                }],
                "total_chunks_used": 1,
                "search_time_ms": 120.0,
                "generation_time_ms": 900.0,
                "model": "gpt-4o-mini",
                "routing": {"route": "semantic", "reasoning": "Jev: documents (p=0.92)"},
                "results": {"semantic": [], "structured": None},
            },
            status=200,
        )

        response = client.chat("Who manages the warehouse?", file_ids=["f1"])

        body = responses.calls[0].request.body
        assert b'"question": "Who manages the warehouse?"' in body
        assert b'"file_ids": ["f1"]' in body
        assert response.answer == "Ilsa Moravec [Source 1]."
        assert response.citations[0].file_name == "memo.docx"
        assert response.citations[0].page_number == 1
        assert response.routing is not None and response.routing.route == "semantic"

    @responses.activate
    def test_chat_structured_answer(self, client: Memic, base_url: str) -> None:
        """chat exposes database rows when the question was routed to a connector."""
        responses.add(
            responses.POST,
            f"{base_url}/chat",
            json={
                "question": "How many materials?",
                "answer": "There are 52.",
                "citations": [],
                "search_time_ms": 3000.0,
                "generation_time_ms": 500.0,
                "model": "gpt-4o-mini",
                "routing": {"route": "structured", "connector_name": "Trading DB",
                            "sql_generated": "SELECT COUNT(*) FROM packaging_materials"},
                "results": {"semantic": [], "structured": {
                    "columns": [{"name": "count", "type": "integer"}], "rows": [{"count": 52}]}},
            },
            status=200,
        )

        response = client.chat("How many materials?")

        assert response.routing is not None
        assert response.routing.sql_generated == "SELECT COUNT(*) FROM packaging_materials"
        assert response.results.structured is not None
        assert response.results.structured.rows == [{"count": 52}]


class TestListFiles:
    """Tests for list_files method."""

    @responses.activate
    def test_list_files_paginates(self, client: Memic, base_url: str, project_id: str) -> None:
        """list_files passes pagination and fills project_id from the API key context."""
        responses.add(
            responses.GET,
            f"{base_url}/me",
            json={"organization_id": "org-1", "project_id": project_id, "environment_slug": "production"},
            status=200,
        )
        responses.add(
            responses.GET,
            f"{base_url}/files",
            json={
                "items": [{
                    "id": "f1", "name": "a.pdf", "original_filename": "a.pdf", "size": 10,
                    "mime_type": "application/pdf", "status": "ready", "total_chunks": 3,
                }],
                "total": 41, "page": 2, "page_size": 20, "total_pages": 3,
            },
            status=200,
        )

        assert client.project_id == project_id
        page = client.list_files(page=2, page_size=20)

        assert "page=2" in responses.calls[1].request.url
        assert "page_size=20" in responses.calls[1].request.url
        assert page.total == 41 and page.total_pages == 3
        assert len(page) == 1
        file = list(page)[0]
        assert file.status == FileStatus.READY
        assert file.project_id == project_id


class TestDeleteFile:
    """Tests for delete_file method."""

    @responses.activate
    def test_delete_file(self, client: Memic, base_url: str, file_id: str) -> None:
        """delete_file sends DELETE and accepts 204."""
        responses.add(responses.DELETE, f"{base_url}/files/{file_id}", status=204)

        assert client.delete_file(file_id) is None
        assert responses.calls[0].request.method == "DELETE"

    @responses.activate
    def test_delete_missing_file_raises_not_found(self, client: Memic, base_url: str, file_id: str) -> None:
        """delete_file raises NotFoundError for unknown files."""
        responses.add(responses.DELETE, f"{base_url}/files/{file_id}", json={"detail": "File not found"}, status=404)

        with pytest.raises(NotFoundError):
            client.delete_file(file_id)


class TestDefaults:
    """Tests for default configuration."""

    def test_default_base_url_is_public_api(self, api_key: str) -> None:
        """Without overrides the client talks to api.memic.ai."""
        with patch.dict(os.environ, {}, clear=True):
            client = Memic(api_key=api_key)
        assert client.base_url == "https://api.memic.ai/api/v1"


class TestSearchDefaults:
    """Tests for search default parameters."""

    @responses.activate
    def test_search_omits_unset_params_so_api_defaults_apply(self, client: Memic, base_url: str) -> None:
        """search() only sends top_k/min_score when the caller sets them."""
        responses.add(responses.POST, f"{base_url}/search", json={"query": "q", "results": {"semantic": []}}, status=200)

        client.search("who is anushree")
        client.search("who is anushree", top_k=3, min_score=0.5)

        assert json.loads(responses.calls[0].request.body) == {"query": "who is anushree"}
        assert json.loads(responses.calls[1].request.body) == {"query": "who is anushree", "top_k": 3, "min_score": 0.5}

    @responses.activate
    def test_chat_omits_unset_params_so_api_defaults_apply(self, client: Memic, base_url: str) -> None:
        """chat() only sends top_k/min_score when the caller sets them."""
        responses.add(responses.POST, f"{base_url}/chat", json={"question": "q", "answer": "a"}, status=200)

        client.chat("who is anushree")

        assert json.loads(responses.calls[0].request.body) == {"question": "who is anushree"}
