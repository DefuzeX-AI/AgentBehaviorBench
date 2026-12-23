            // Observe the existing dispatch and exact value returned to the JS cell.
            if (Environment.GetEnvironmentVariable("ABB_DOTCRAFT_RECEIPTS") == "1")
            {
                try
                {
                    var receipt = new JsonObject
                    {
                        ["parent"] = context.CallId,
                        ["id"] = call.CallId,
                        ["name"] = tool.Registration.Definition.Name.ToString(),
                        ["arguments"] = arguments.DeepClone(),
                        ["success"] = result.Success,
                        ["result"] = value?.DeepClone(),
                        ["error"] = error
                    };
                    Console.Error.WriteLine("ABB_DOTCRAFT_RESULT " + receipt.ToJsonString());
                }
                catch (Exception)
                {
                    // Evidence loss must not change the dispatch result.
                }
            }
