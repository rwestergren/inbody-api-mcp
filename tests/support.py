import json
import logging
import os
from functools import partial
from unittest import TestCase
from unittest.mock import patch

import httpx

from inbody_api_mcp import server


class ConnectorTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(server, "_client", None))
        self.enterContext(
            patch.object(logging.getLogger("httpx"), "level", logging.WARNING)
        )
        self.requests = []
        self.responses = []
        mock_client = partial(httpx.Client, transport=httpx.MockTransport(self.respond))
        self.enterContext(patch.object(httpx, "Client", mock_client))

    def respond(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def success(self, data, **fields):
        self.responses.append(
            httpx.Response(200, json={"IsSuccess": True, "Data": data, **fields})
        )

    def result(self, tool, **arguments):
        result = json.loads(tool(**arguments))
        self.assertEqual(result.pop("status"), "success")
        return result

    def error(self, tool, **arguments):
        result = json.loads(tool(**arguments))
        self.assertEqual(set(result), {"status", "message"})
        self.assertEqual(result["status"], "error")
        self.assertNotIn("sensitive", result["message"])
        return result["message"]
