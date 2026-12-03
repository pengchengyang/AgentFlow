// -----------------------------------------------------------------------
// <copyright company="Your Company" file="IniFileConverterNode.cs">
//     Copyright (c) Your Company. All rights reserved.
// </copyright>
// -----------------------------------------------------------------------

using System.Text;
using System.Text.Json;
using AgentFlow.Contracts;
using AgentFlow.Shared.RTS.CFG.Broadcasts;
using BroadcastKit;
using BroadcastKit.Contracts;
using Microsoft.Extensions.Logging;

namespace Node.IniFileConverter;

/// <summary>
/// Converts encrypted .rwi settings files to readable .ini text files and back, using the
/// same AES-GCM format as .rw workflow files (WorkflowFileCrypto with a shared key and
/// magic; only the extension differs). Inputs and outputs are file paths; conversion
/// writes a sibling file with the same base name in the same directory, atomically
/// replacing an existing destination. Output pins publish only after conversion, and
/// only when connected, using the full absolute path.
/// </summary>
/// <remarks>
/// Optional <c>RwiPath</c> and <c>IniPath</c> parameters are static absolute paths resolved
/// once at <see cref="Run"/>: the file is read, parsed to the same INI JSON shape emitted by
/// Node.ReadIniFile, and published through <see cref="_jsonOutputPin"/>. The parameter path
/// chain does not write a conversion file or publish a path output. Whenever settings JSON
/// is produced (from a parameter path or from a path received on an input pin) it is also
/// broadcast on <see cref="CFGBroadcastSubscriptions.CFGIniFileSettings"/>, regardless of
/// whether any subscriber exists.
/// </remarks>
public sealed class IniFileConverterNode : BaseNode
{
    private const string RwiExtension = ".rwi";
    private const string IniExtension = ".ini";

    private readonly BasePin _rwiInputPin =
        new("input_path_rwi", DataType.STRING, PinDirection.Input, required: false);

    private readonly BasePin _iniInputPin =
        new("input_path_ini", DataType.STRING, PinDirection.Input, required: false);

    private readonly BasePin _iniOutputPin =
        new("output_path_ini", DataType.STRING, PinDirection.Output);

    private readonly BasePin _rwiOutputPin =
        new("output_path_rwi", DataType.STRING, PinDirection.Output);

    private readonly BasePin _jsonOutputPin =
        new("output_string_json", DataType.STRING, PinDirection.Output);

    private ILogger? _logger;

    private ITopicBus? _topicBus;

    public IniFileConverterNode()
    {
        Uuid = "2BDF5291-88D8-4665-8AA8-F8081EB49EF7";
        AddParam();
        AddPins();
    }

    public override string Name => "Ini File Converter";
    public override string DisplayName { get; set; } = "Ini File Converter";
    public override string Category => "C";

    public override void AddPins()
    {
        AddInputPin(_rwiInputPin);
        AddInputPin(_iniInputPin);
        AddOutputPin(_iniOutputPin);
        AddOutputPin(_rwiOutputPin);
        AddOutputPin(_jsonOutputPin);
    }

    protected override void AddParam()
    {
        base.AddParam();
        AddParameter(new NodeParameter(
            "RwiPath", typeof(string), string.Empty, isEditable: true,
            group: "General", zone: "IniConverterZone"));
        AddParameter(new NodeParameter(
            "IniPath", typeof(string), string.Empty, isEditable: true,
            group: "General", zone: "IniConverterZone"));
    }

    public override void Configure(IReadOnlyDictionary<string, object?> parameters)
    {
        if (parameters.TryGetValue("RwiPath", out var rwi))
            Param("RwiPath").Value = ParameterValues.GetString(rwi, string.Empty) ?? string.Empty;
        if (parameters.TryGetValue("IniPath", out var ini))
            Param("IniPath").Value = ParameterValues.GetString(ini, string.Empty) ?? string.Empty;
    }

    public override Task Initialize(INodeContext context, CancellationToken ct = default)
    {
        _logger = context.Logger;
        _topicBus = ResolveTopicBus(context);
        return Task.CompletedTask;
    }

    public override Task Run(INodeContext context, CancellationToken ct = default)
    {
        _logger = context.Logger;
        _topicBus = ResolveTopicBus(context);
        Running = true;

        TryPublishFromParameterPath("RwiPath", isRwi: true);
        TryPublishFromParameterPath("IniPath", isRwi: false);

        _logger?.LogTrace("Ini File Converter is running.");
        return Task.CompletedTask;
    }

    public override Task Stop(INodeContext context, CancellationToken ct = default)
    {
        Running = false;
        _topicBus = null;
        _logger = null;
        return Task.CompletedTask;
    }

    public override Task Shutdown(INodeContext context, CancellationToken ct = default)
        => Task.CompletedTask;

    public override void ReceiveSample(BasePin pin, Sample? value)
    {
        if (value is not StringSample { StringValue: { } inputPath } ||
            string.IsNullOrWhiteSpace(inputPath))
        {
            return;
        }

        try
        {
            if (ReferenceEquals(pin, _rwiInputPin))
                ConvertRwiToIni(inputPath.Trim());
            else if (ReferenceEquals(pin, _iniInputPin))
                ConvertIniToRwi(inputPath.Trim());
        }
        catch (Exception ex)
        {
            _logger?.LogError(
                ex,
                "Ini File Converter failed for input {InputPath}: {Message}",
                inputPath,
                ex.Message);
        }
    }

    private void ConvertRwiToIni(string rwiPath)
    {
        var fullRwiPath = Path.GetFullPath(rwiPath);
        EnsureFile(fullRwiPath, RwiExtension);
        var ini = WorkflowFileCrypto.Decrypt(File.ReadAllBytes(fullRwiPath));
        ValidateIni(ini, fullRwiPath);

        var iniPath = Path.GetFullPath(Path.ChangeExtension(fullRwiPath, IniExtension));
        WriteAtomicText(iniPath, ini);
        _logger?.LogInformation(
            "Ini File Converter decrypted {RwiPath} to {IniPath}.",
            fullRwiPath,
            iniPath);
        PublishPath(_iniOutputPin, iniPath, "decrypted INI path");
        PublishJsonFromIni(ini, $"decrypted RWI {fullRwiPath}");
    }

    private void ConvertIniToRwi(string iniPath)
    {
        var fullIniPath = Path.GetFullPath(iniPath);
        EnsureFile(fullIniPath, IniExtension);
        var ini = File.ReadAllText(fullIniPath, Encoding.UTF8);
        ValidateIni(ini, fullIniPath);

        var rwiPath = Path.GetFullPath(Path.ChangeExtension(fullIniPath, RwiExtension));
        var encrypted = WorkflowFileCrypto.Encrypt(ini);
        WriteAtomicBytes(rwiPath, encrypted);
        _logger?.LogInformation(
            "Ini File Converter encrypted {IniPath} to {RwiPath}.",
            fullIniPath,
            rwiPath);
        PublishPath(_rwiOutputPin, rwiPath, "encrypted RWI path");
        PublishJsonFromIni(ini, $"INI file {fullIniPath}");
    }

    /// <summary>
    /// Resolves a configured parameter path once at <see cref="Run"/>. The file is read and
    /// parsed to settings JSON only; no conversion file is written and no path pin fires.
    /// Failures are logged and leave the node running.
    /// </summary>
    private void TryPublishFromParameterPath(string paramName, bool isRwi)
    {
        var path = ParameterValues.GetString(Param(paramName).Value);
        if (string.IsNullOrWhiteSpace(path))
            return;

        try
        {
            var fullPath = Path.GetFullPath(path.Trim());
            if (isRwi)
            {
                EnsureFile(fullPath, RwiExtension);
                var ini = WorkflowFileCrypto.Decrypt(File.ReadAllBytes(fullPath));
                ValidateIni(ini, fullPath);
                PublishJsonFromIni(ini, $"parameter RWI file {fullPath}");
            }
            else
            {
                EnsureFile(fullPath, IniExtension);
                var ini = File.ReadAllText(fullPath, Encoding.UTF8);
                ValidateIni(ini, fullPath);
                PublishJsonFromIni(ini, $"parameter INI file {fullPath}");
            }
        }
        catch (Exception ex)
        {
            _logger?.LogError(
                ex,
                "Ini File Converter failed to publish settings JSON from parameter {Parameter}: {Message}",
                paramName,
                ex.Message);
        }
    }

    private void PublishPath(BasePin outputPin, string path, string operation)
    {
        if (outputPin.TargetCount == 0)
        {
            _logger?.LogWarning(
                "Ini File Converter generated {Path}, but output pin {Pin} is not connected.",
                path,
                outputPin.Name);
            return;
        }

        var sample = StringSample.CreateSample();
        sample.SetValue(path, outputPin.Name);
        outputPin.SendSampleWithDispatchLog(sample, operation);
    }

    /// <summary>
    /// Parses INI plain text into the shared ReadIniFile JSON shape and publishes it through
    /// <see cref="_jsonOutputPin"/>. Parse failures are logged and do not stop the node.
    /// </summary>
    private void PublishJsonFromIni(string iniText, string source)
    {
        if (!IniFileParser.TryParse(iniText, out var parsed, out var parseError))
        {
            _logger?.LogError(
                "Ini File Converter failed to parse INI from {Source}: {Error}.",
                source,
                parseError);
            return;
        }

        foreach (var warning in parsed.Warnings)
        {
            _logger?.LogWarning(
                "Ini File Converter parsed {Source} with warning: {Warning}.",
                source,
                warning);
        }

        var json = JsonSerializer.Serialize(parsed.Values);

        // The settings JSON is always broadcast, regardless of whether any subscriber exists.
        _ = BroadcastSettingsAsync(json, source);

        if (_jsonOutputPin.TargetCount == 0)
        {
            _logger?.LogWarning(
                "Ini File Converter generated settings JSON for {Source}, but output pin {Pin} is not connected.",
                source,
                _jsonOutputPin.Name);
            return;
        }

        var sample = StringSample.CreateSample();
        sample.SetValue(json, _jsonOutputPin.Name);
        _jsonOutputPin.SendSampleWithDispatchLog(sample, $"settings JSON from {source}");
    }

    private async Task BroadcastSettingsAsync(string json, string source)
    {
        try
        {
            var sample = StringSample.CreateSample();
            sample.SetValue(json, "json");

            await (_topicBus ?? TopicBus.Instance).PublishAsync(
                CFGBroadcastSubscriptions.CFGIniFileSettings,
                BroadcastTopicMessage.FromSample(sample),
                ct: CancellationToken.None).ConfigureAwait(false);

            _logger?.LogInformation(
                "Ini File Converter broadcast settings JSON from {Source} on {Topic}; length={Length}.",
                source,
                CFGBroadcastSubscriptions.CFGIniFileSettings,
                json.Length);
        }
        catch (Exception ex)
        {
            _logger?.LogError(
                ex,
                "Ini File Converter failed to broadcast settings JSON from {Source} on {Topic}: {Message}",
                source,
                CFGBroadcastSubscriptions.CFGIniFileSettings,
                ex.Message);
        }
    }

    private static ITopicBus ResolveTopicBus(INodeContext context) =>
        context.GetService<ITopicBus>() ?? TopicBus.Instance;

    private static void EnsureFile(string path, string expectedExtension)
    {
        if (!File.Exists(path))
            throw new FileNotFoundException("Settings file not found.", path);
        if (!Path.GetExtension(path).Equals(expectedExtension, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException(
                $"Expected a '{expectedExtension}' settings file, got '{path}'.");
    }

    /// <summary>
    /// Lightweight content check: deep INI syntax validation stays with Node.ReadIniFile at
    /// workflow runtime. Rejects empty payloads and payloads without a single section header
    /// or non-comment line, which would otherwise silently encrypt a wrong file.
    /// </summary>
    private static void ValidateIni(string ini, string path)
    {
        if (string.IsNullOrWhiteSpace(ini))
            throw new InvalidDataException($"The settings file is empty: '{path}'.");

        foreach (var rawLine in ini.Split('\n'))
        {
            var line = rawLine.Trim('\r', ' ', '\t');
            if (line.Length == 0 || line.StartsWith('#') || line.StartsWith(';'))
                continue;

            return;
        }

        throw new InvalidDataException(
            $"The settings file has no section header and no content line: '{path}'.");
    }

    private static void WriteAtomicText(string path, string text)
    {
        var temp = path + ".tmp";
        File.WriteAllText(temp, text, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
        File.Move(temp, path, overwrite: true);
    }

    private static void WriteAtomicBytes(string path, byte[] payload)
    {
        var temp = path + ".tmp";
        File.WriteAllBytes(temp, payload);
        File.Move(temp, path, overwrite: true);
    }

    private NodeParameter Param(string name) => NodeParameters.First(p => p.Name == name);
}
