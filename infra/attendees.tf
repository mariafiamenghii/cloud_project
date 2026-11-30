# ------------------------------------------------
# ATTENDEES AND CHECK-IN (associations)
# GET  /my-events/{eventId}/attendees -> buyers of an event the caller owns
# POST /check-ins                     -> validate a scanned ticket QR, mark it used
# The Lambda checks the artist/admin group and event ownership, like delete_event.
# ------------------------------------------------
data "archive_file" "attendees" {
  type        = "zip"
  source_file = "${path.module}/../lambdas/attendees/index.py"
  output_path = "${path.module}/attendees.zip"
}

resource "aws_lambda_function" "attendees" {
  function_name    = "${var.prefix}-attendees"
  role             = data.aws_iam_role.lab.arn
  runtime          = "python3.12"
  handler          = "index.handler"
  filename         = data.archive_file.attendees.output_path
  source_code_hash = data.archive_file.attendees.output_base64sha256
  timeout          = 15

  environment {
    variables = {
      EVENTS_TABLE  = aws_dynamodb_table.events.name
      ORDERS_TABLE  = aws_dynamodb_table.orders.name
      TICKETS_TABLE = aws_dynamodb_table.tickets.name
      USER_POOL_ID  = aws_cognito_user_pool.main.id
    }
  }
}

resource "aws_apigatewayv2_integration" "attendees" {
  api_id                 = aws_apigatewayv2_api.http.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.attendees.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "attendees" {
  for_each           = toset(["GET /my-events/{eventId}/attendees", "POST /check-ins"])
  api_id             = aws_apigatewayv2_api.http.id
  route_key          = each.key
  target             = "integrations/${aws_apigatewayv2_integration.attendees.id}"
  authorization_type = "JWT"
  authorizer_id      = aws_apigatewayv2_authorizer.cognito.id
}

resource "aws_lambda_permission" "attendees" {
  statement_id  = "AllowAPIGatewayAttendees"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.attendees.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/*/*"
}
