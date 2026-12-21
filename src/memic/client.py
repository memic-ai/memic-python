"""Main Memic client for interacting with the API."""

import mimetypes
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import requests

from ._version import __version__
from .exceptions import APIError, AuthenticationError, MemicError, NotFoundError
from .types import (
    ChatResponse,
    Citation,
    ColumnInfo,
    File,
    FileList,
    FileStatus,
    MetadataFilters,
    Project,
    Prompt,
    ResultsContainer,
    SearchResult,
    SearchResults,
    SearchRouting,
    StructuredResult,
)


class Memic:
    """Memic SDK client for file uploads and semantic search.

    All context (organization, project, environment) is auto-resolved
    from your API key. No IDs needed in method calls.

    Example:
        >>> from memic import Memic, MetadataFilters
        >>>
        >>> client = Memic(api_key="mk_...")  # or use MEMIC_API_KEY env var
        >>>
        >>> # Upload a file
        >>> file = client.upload_file("/path/to/doc.pdf")
        >>>
        >>> # Search with filters
        >>> results = client.search(
        ...     query="key findings",
        ...     filters=MetadataFilters(reference_id="TG_G1_Math")
        ... )
    """

    DEFAULT_BASE_URL = "https://api.memic.ai/api/v1"
    DEFAULT_TIMEOUT = 30
    DEFAULT_POLL_INTERVAL = 2.0
    DEFAULT_POLL_TIMEOUT = 300

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """Initialize the Memic client.

        Args:
            api_key: Memic API key. If not provided, reads from MEMIC_API_KEY env var.
            base_url: Override the API base URL (for development/testing).
            timeout: Request timeout in seconds (default: 30).

        Raises:
            AuthenticationError: If no API key is provided or found in environment.
        """
        self.api_key = api_key or os.environ.get("MEMIC_API_KEY")
        if not self.api_key:
            raise AuthenticationError(
                "No API key provided. Pass api_key parameter or set MEMIC_API_KEY env var."
            )

        self.base_url = (
            base_url or os.environ.get("MEMIC_BASE_URL") or self.DEFAULT_BASE_URL
        ).rstrip("/")
        self.timeout = timeout
        self._org_id: Optional[str] = None
        self._project_id: Optional[str] = None
        self._env_slug: Optional[str] = None

        self._session = requests.Session()
        self._session.headers.update({
            "X-API-Key": self.api_key,
            "User-Agent": f"memic-python/{__version__}",
            "Content-Type": "application/json",
        })

    def _ensure_context(self) -> None:
        """Fetch org/project/environment context from the API key (once)."""
        if self._org_id is not None:
            return
        response = self._request("GET", "/me")
        self._org_id = str(response["organization_id"])
        if response.get("project_id"):
            self._project_id = str(response["project_id"])
        if response.get("environment_slug"):
            self._env_slug = response["environment_slug"]

    @property
    def org_id(self) -> str:
        """Get organization ID (fetched from API key on first access)."""
        self._ensure_context()
        assert self._org_id is not None
        return self._org_id

    @property
    def project_id(self) -> Optional[str]:
        """Get project ID resolved from the API key (if environment-scoped)."""
        self._ensure_context()
        return self._project_id

    @property
    def environment_slug(self) -> Optional[str]:
        """Get environment slug resolved from the API key (if environment-scoped)."""
        self._ensure_context()
        return self._env_slug

    def _request(
        self,
        method: str,
        path: str,
        json: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Make an HTTP request to the API.

        Args:
            method: HTTP method (GET, POST, PUT, DELETE).
            path: API path (will be prefixed with base_url).
            json: JSON body for POST/PUT requests.
            params: Query parameters.

        Returns:
            Parsed JSON response.

        Raises:
            AuthenticationError: For 401/403 responses.
            NotFoundError: For 404 responses.
            APIError: For other error responses.
        """
        url = f"{self.base_url}{path}"

        try:
            response = self._session.request(
                method=method,
                url=url,
                json=json,
                params=params,
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise APIError(f"Request failed: {e}")

        if response.status_code == 401 or response.status_code == 403:
            raise AuthenticationError(self._get_error_message(response))
        elif response.status_code == 404:
            raise NotFoundError(self._get_error_message(response))
        elif response.status_code >= 400:
            raise APIError(
                self._get_error_message(response),
                status_code=response.status_code,
                response_body=response.text,
            )

        if response.status_code == 204:
            return {}

        result: Dict[str, Any] = response.json()
        return result

    def _get_error_message(self, response: requests.Response) -> str:
        """Extract error message from response."""
        try:
            data: Dict[str, Any] = response.json()
            detail = data.get("detail")
            if detail is not None:
                return str(detail)
            message = data.get("message")
            if message is not None:
                return str(message)
            return response.text or f"HTTP {response.status_code}"
        except Exception:
            return response.text or f"HTTP {response.status_code}"

    def list_projects(self) -> List[Project]:
        """List all projects in the organization.

        Returns:
            List of Project objects.

        Example:
            >>> projects = client.list_projects()
            >>> for p in projects:
            ...     print(f"{p.name}: {p.id}")
        """
        response = self._request("GET", "/projects")
        if isinstance(response, list):
            return [Project(**p) for p in response]
        return []

    def upload_file(
        self,
        file_path: Union[str, Path],
        wait_for_ready: bool = True,
        reference_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        poll_timeout: float = DEFAULT_POLL_TIMEOUT,
        project_id: Optional[str] = None,  # Deprecated — ignored
    ) -> File:
        """Upload a file to a project.

        Uses the 3-step presigned URL flow:
        1. Initialize upload to get presigned URL
        2. PUT file directly to storage
        3. Confirm upload to trigger processing

        The target project and environment are automatically resolved from
        your API key — no IDs needed.

        Args:
            file_path: Path to the file to upload.
            wait_for_ready: If True, poll until file is READY (default: True).
            reference_id: Optional reference ID for external system linking.
            metadata: Optional metadata key-value pairs.
            poll_interval: Seconds between status polls (default: 2.0).
            poll_timeout: Max seconds to wait for READY status (default: 300).
            project_id: Deprecated — ignored, project is resolved from API key.

        Returns:
            File object with current status.

        Raises:
            FileNotFoundError: If file_path doesn't exist.
            MemicError: If file processing fails.

        Example:
            >>> file = client.upload_file(
            ...     file_path="/path/to/doc.pdf",
            ...     reference_id="lesson_123"
            ... )
            >>> print(f"Uploaded: {file.id}, status: {file.status}")
        """
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        # Get file info
        file_size = file_path.stat().st_size
        mime_type, _ = mimetypes.guess_type(str(file_path))
        mime_type = mime_type or "application/octet-stream"

        # Step 1: Initialize upload
        init_payload: Dict[str, Any] = {
            "filename": file_path.name,
            "size": file_size,
            "mime_type": mime_type,
        }
        if reference_id:
            init_payload["reference_id"] = reference_id
        if metadata:
            init_payload["metadata"] = metadata

        init_response = self._request(
            "POST",
            "/files/init",
            json=init_payload,
        )

        file_id = init_response["file_id"]
        upload_url = init_response["upload_url"]

        # Step 2: PUT file to presigned URL
        with open(file_path, "rb") as f:
            put_response = requests.put(
                upload_url,
                data=f,
                headers={"Content-Type": mime_type},
                timeout=self.timeout * 10,  # Longer timeout for uploads
            )
            if put_response.status_code >= 400:
                raise APIError(
                    f"Failed to upload file to storage: {put_response.text}",
                    status_code=put_response.status_code,
                )

        # Step 3: Confirm upload
        confirm_response = self._request(
            "POST",
            f"/files/{file_id}/confirm",
        )

        file = File(**self._normalize_file_response(confirm_response))

        # Wait for ready if requested
        if wait_for_ready:
            file = self.wait_for_ready(
                file_id=file.id,
                poll_interval=poll_interval,
                poll_timeout=poll_timeout,
            )

        return file

    def get_file_status(self, file_id: str, project_id: Optional[str] = None) -> File:
        """Get the current status of a file.

        Args:
            file_id: File ID to check.
            project_id: Deprecated — ignored, project is resolved from API key.

        Returns:
            File object with current status.

        Example:
            >>> file = client.get_file_status(file_id)
            >>> print(f"Status: {file.status}, is_processing: {file.status.is_processing}")
        """
        response = self._request(
            "GET",
            f"/files/{file_id}/status",
        )
        return File(**self._normalize_file_response(response))

    def wait_for_ready(
        self,
        file_id: str,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        poll_timeout: float = DEFAULT_POLL_TIMEOUT,
        project_id: Optional[str] = None,
    ) -> File:
        """Wait for a file to reach READY status.

        Args:
            file_id: File ID to wait for.
            poll_interval: Seconds between status checks (default: 2.0).
            poll_timeout: Max seconds to wait (default: 300).
            project_id: Deprecated — ignored, project is resolved from API key.

        Returns:
            File object with READY status.

        Raises:
            MemicError: If file processing fails or timeout is reached.
        """
        start_time = time.time()

        while True:
            file = self.get_file_status(file_id)

            if file.status == FileStatus.READY:
                return file

            if file.status.is_failed:
                raise MemicError(
                    f"File processing failed with status {file.status.value}: "
                    f"{file.error_message or 'Unknown error'}"
                )

            elapsed = time.time() - start_time
            if elapsed >= poll_timeout:
                raise MemicError(
                    f"Timeout waiting for file to be ready. "
                    f"Current status: {file.status.value}"
                )

            time.sleep(poll_interval)

    def search(
        self,
        query: str,
        project_id: Optional[str] = None,
        file_ids: Optional[List[str]] = None,
        top_k: Optional[int] = None,
        min_score: Optional[float] = None,
        filters: Optional[MetadataFilters] = None,
    ) -> SearchResults:
        """Search for content across documents.

        Args:
            query: Search query text.
            project_id: Optional project ID to limit search scope.
            file_ids: Optional list of file IDs to search within.
            top_k: Number of results to return (max 50). Omit to use the API default (10).
            min_score: Minimum similarity score threshold. Omit to use the API default
                (0.3); relevant matches typically score 0.3-0.6.
            filters: Optional metadata filters (reference_id, page_number, etc.).

        Returns:
            SearchResults object containing matching chunks.

        Example:
            >>> results = client.search(
            ...     query="key findings",
            ...     project_id="...",
            ...     filters=MetadataFilters(
            ...         reference_id="TG_G1_Math",
            ...         page_range=PageRange(gte=1, lte=50)
            ...     )
            ... )
            >>> for result in results:
            ...     print(f"[{result.score:.2f}] {result.file_name}: {result.content[:100]}")
        """
        # Only send tuning params the caller set, so the API owns the defaults
        payload: Dict[str, Any] = {"query": query}
        if top_k is not None:
            payload["top_k"] = top_k
        if min_score is not None:
            payload["min_score"] = min_score

        if project_id:
            payload["project_id"] = project_id
        if file_ids:
            payload["file_ids"] = file_ids
        if filters:
            payload["metadata_filters"] = filters.to_api_format()

        response = self._request(
            "POST",
            "/search",
            json=payload,
        )

        results = self._parse_results(response.get("results", {}))
        return SearchResults(
            query=response.get("query", query),
            results=results,
            routing=self._parse_routing(response.get("routing")),
            total_results=response.get("total_results", len(results.semantic)),
            search_time_ms=response.get("search_time_ms", 0.0),
        )

    def chat(
        self,
        question: str,
        file_ids: Optional[List[str]] = None,
        top_k: Optional[int] = None,
        min_score: Optional[float] = None,
    ) -> ChatResponse:
        """Ask a question and get an answer grounded in your documents and databases.

        Memic routes the question to documents, a connected database, or both,
        retrieves the relevant context and generates the answer.

        Args:
            question: The question to answer (max 1000 characters).
            file_ids: Optional list of file IDs to restrict document context to.
            top_k: Number of document chunks to use as context (max 20). Omit to use
                the API default (5).
            min_score: Minimum similarity score for document chunks. Omit to use the
                API default (0.2).

        Returns:
            ChatResponse with the answer, citations and routing details.

        Example:
            >>> response = client.chat("What were the key findings?")
            >>> print(response.answer)
        """
        payload: Dict[str, Any] = {"question": question}
        if top_k is not None:
            payload["top_k"] = top_k
        if min_score is not None:
            payload["min_score"] = min_score
        if file_ids:
            payload["file_ids"] = file_ids

        response = self._request("POST", "/chat", json=payload)

        citations = [
            Citation(
                chunk_id=str(c.get("chunk_id", "")),
                file_id=str(c.get("file_id", "")),
                file_name=c.get("file_name", ""),
                chunk_index=c.get("chunk_index", 0),
                page_number=c.get("page_number"),
                content_snippet=c.get("content_snippet", ""),
                score=c.get("score", 0.0),
            )
            for c in response.get("citations", [])
        ]
        return ChatResponse(
            question=response.get("question", question),
            answer=response.get("answer", ""),
            citations=citations,
            routing=self._parse_routing(response.get("routing")),
            results=self._parse_results(response.get("results") or {}),
            model=response.get("model", ""),
            total_chunks_used=response.get("total_chunks_used", 0),
            search_time_ms=response.get("search_time_ms", 0.0),
            generation_time_ms=response.get("generation_time_ms", 0.0),
        )

    def list_files(self, page: int = 1, page_size: int = 50) -> FileList:
        """List files in the API key's environment, newest first.

        Args:
            page: Page number, starting at 1.
            page_size: Files per page (default: 50, max: 100).

        Returns:
            FileList with the files on this page and pagination totals.

        Example:
            >>> for f in client.list_files():
            ...     print(f.original_filename, f.status)
        """
        response = self._request("GET", "/files", params={"page": page, "page_size": page_size})
        items = []
        for item in response.get("items", []):
            fields = self._normalize_file_response(item)
            # List items don't carry project_id; files belong to the API key's project
            fields["project_id"] = str(item.get("project_id") or self._project_id or "")
            items.append(File(**fields))
        return FileList(
            items=items,
            total=response.get("total", len(items)),
            page=response.get("page", page),
            page_size=response.get("page_size", page_size),
            total_pages=response.get("total_pages", 0),
        )

    def delete_file(self, file_id: str) -> None:
        """Delete a file and its indexed content.

        Args:
            file_id: ID of the file to delete.

        Raises:
            NotFoundError: If the file doesn't exist in this environment.

        Example:
            >>> client.delete_file(file.id)
        """
        self._request("DELETE", f"/files/{file_id}")

    def _parse_results(self, results_data: Dict[str, Any]) -> ResultsContainer:
        """Parse the nested semantic/structured results returned by search and chat."""
        # Parse semantic/document results
        semantic_results = [
            SearchResult(
                chunk_id=str(r.get("chunk_id", "")),
                file_id=str(r.get("file_id", "")),
                file_name=r.get("file_name", ""),
                content=r.get("content", ""),
                score=r.get("score", 0.0),
                chunk_index=r.get("chunk_index", 0),
                page_number=r.get("page_number"),
                start_page=r.get("start_page"),
                end_page=r.get("end_page"),
                project_id=str(r.get("project_id")) if r.get("project_id") else None,
                reference_id=r.get("reference_id"),
                category=r.get("category"),
                document_type=r.get("document_type"),
                bounding_boxes=r.get("bounding_boxes"),
            )
            for r in results_data.get("semantic", [])
        ]

        # Parse structured/database results with column metadata
        structured_result = None
        structured_data = results_data.get("structured")
        if structured_data:
            columns = [
                ColumnInfo(
                    name=c.get("name", ""),
                    type=c.get("type", "unknown"),
                    description=c.get("description"),
                )
                for c in structured_data.get("columns", [])
            ]
            structured_result = StructuredResult(
                columns=columns,
                rows=structured_data.get("rows", []),
            )

        return ResultsContainer(
            semantic=semantic_results,
            structured=structured_result,
        )

    def _parse_routing(self, routing_data: Optional[Dict[str, Any]]) -> Optional[SearchRouting]:
        """Parse routing details (which source answered and why)."""
        if not routing_data:
            return None
        return SearchRouting(
            route=routing_data.get("route", "semantic"),
            reasoning=routing_data.get("reasoning"),
            connector_id=routing_data.get("connector_id"),
            connector_name=routing_data.get("connector_name"),
            sql_generated=routing_data.get("sql_generated"),
            sql_explanation=routing_data.get("sql_explanation"),
        )

    def get_prompt(self, name: str) -> Prompt:
        """Fetch the live version of a prompt by name.

        Prompts are scoped to the environment your API key belongs to —
        the same ``name`` can exist independently in staging and production.
        Returns the currently-live version of the prompt; edits that haven't
        been promoted are not visible via the SDK.

        Args:
            name: Unique prompt name within the API key's environment.

        Returns:
            A :class:`Prompt` with the markdown body and detected variables.
            Call :meth:`Prompt.render` to substitute values.

        Raises:
            NotFoundError: If no prompt with that name exists in this
                environment, or if it exists but has no live version.

        Example:
            >>> prompt = client.get_prompt("summarizer")
            >>> message = prompt.render(topic="Memic", lang="en")
            >>> # pass `message` to your LLM of choice
        """
        response = self._request("GET", f"/prompts/{name}")
        return Prompt(**response)

    def _normalize_file_response(self, response: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize file response fields to match File model."""
        return {
            "id": str(response.get("id", "")),
            "name": response.get("name", ""),
            "original_filename": response.get("original_filename", ""),
            "size": response.get("size", 0),
            "mime_type": response.get("mime_type", ""),
            "project_id": str(response.get("project_id", "")),
            "status": response.get("status", "uploading"),
            "reference_id": response.get("reference_id"),
            "error_message": response.get("error_message"),
            "total_chunks": response.get("total_chunks", 0),
            "total_embeddings": response.get("total_embeddings", 0),
            "created_at": response.get("created_at"),
            "updated_at": response.get("updated_at"),
        }
