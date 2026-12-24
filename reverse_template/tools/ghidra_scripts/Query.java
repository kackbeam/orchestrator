// Exports facts about the program, or decompiles chosen functions. Driven by a JSON request file.
import com.google.gson.*;
import ghidra.app.decompiler.*;
import ghidra.app.script.GhidraScript;
import ghidra.app.util.PseudoDisassembler;
import ghidra.program.model.address.Address;
import ghidra.program.model.data.StringDataInstance;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.*;
import ghidra.program.model.scalar.Scalar;
import ghidra.program.model.symbol.Reference;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

public class Query extends GhidraScript {
    private static final int MAX_TEXT = 300;

    public void run() throws Exception {
        String text = Files.readString(Path.of(getScriptArgs()[0]), StandardCharsets.UTF_8);
        JsonObject request = JsonParser.parseString(text).getAsJsonObject();
        boolean all = request.get("action").getAsString().equals("facts");
        String result = all ? new Gson().toJson(facts()) : decompile(request.getAsJsonArray("addresses"));
        if (all) decompileAll(Path.of(request.get("code").getAsString()), request.get("code_seconds").getAsLong());
        Files.writeString(Path.of(request.get("out").getAsString()), result, StandardCharsets.UTF_8);
    }

    /** The code of every function, one JSON line for each. Stops when the time is up: the rest is decompiled when asked for. */
    private void decompileAll(Path file, long seconds) throws Exception {
        long end = System.currentTimeMillis() + seconds * 1000;
        Gson gson = new Gson();
        DecompInterface decompiler = new DecompInterface();
        decompiler.openProgram(currentProgram);
        try (java.io.BufferedWriter out = Files.newBufferedWriter(file, StandardCharsets.UTF_8)) {
            for (Function f : currentProgram.getListing().getFunctions(true)) {
                monitor.checkCancelled();
                if (System.currentTimeMillis() > end) break;
                DecompileResults r = decompiler.decompileFunction(f, 30, monitor);
                if (!r.decompileCompleted()) continue;
                out.write(gson.toJson(List.of(key(f.getEntryPoint()), r.getDecompiledFunction().getC())));
                out.write('\n');
            }
        } finally {
            decompiler.dispose();
        }
    }

    private String key(Address a) {
        return Long.toHexString(a.getOffset());
    }

    private Map<String, Object> facts() throws Exception {
        prepareAmiga();
        Listing listing = currentProgram.getListing();
        Map<String, Set<String>> users = new HashMap<>();
        Map<String, Object> functions = new LinkedHashMap<>();
        for (Function f : listing.getFunctions(true)) {
            monitor.checkCancelled();
            Set<String> calls = new TreeSet<>(), imports = new TreeSet<>(), constants = new TreeSet<>(), strings = new TreeSet<>();
            for (Function c : f.getCalledFunctions(monitor)) {
                Function real = c.isThunk() ? c.getThunkedFunction(true) : c;
                if (real.isExternal()) imports.add(real.getName());
                if (!c.isExternal()) calls.add(key(c.getEntryPoint()));
            }
            for (Instruction ins : listing.getInstructions(f.getBody(), true)) {
                for (int i = 0; i < ins.getNumOperands(); i++)
                    for (Object o : ins.getOpObjects(i))
                        if (o instanceof Scalar s) constants.add("0x" + Long.toHexString(s.getUnsignedValue()));
                for (Reference r : ins.getReferencesFrom()) {
                    Data d = r.getToAddress().isMemoryAddress() ? listing.getDataContaining(r.getToAddress()) : null;
                    String value = d == null ? null : stringOf(d);
                    if (value == null) continue;
                    strings.add(value);
                    users.computeIfAbsent(key(d.getAddress()), k -> new TreeSet<>()).add(key(f.getEntryPoint()));
                }
            }
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("name", f.getName());
            row.put("size", f.getBody().getNumAddresses());
            row.put("calls", calls);
            row.put("imports", imports);
            row.put("strings", strings);
            row.put("constants", constants);
            functions.put(key(f.getEntryPoint()), row);
        }
        List<Object> all = new ArrayList<>();
        for (Data d : listing.getDefinedData(true)) {
            String value = stringOf(d);
            if (value == null) continue;
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("address", key(d.getAddress()));
            row.put("text", value);
            row.put("used_by", users.getOrDefault(key(d.getAddress()), Set.of()));
            all.add(row);
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("sha256", currentProgram.getExecutableSHA256());
        out.put("language", currentProgram.getLanguageID().toString());
        out.put("blocks", blocks());
        out.put("functions", functions);
        out.put("strings", all);
        return out;
    }

    /** Programs made by amiga.py. Does nothing for others. */
    private void prepareAmiga() throws Exception {
        boolean amiga = false;
        for (MemoryBlock b : currentProgram.getMemory().getBlocks())
            if (b.getName().startsWith(".amiga_hw")) {
                b.setVolatile(true);     // hardware registers: each read and write counts, so the decompiler must keep them all
                amiga = true;
            }
        if (!amiga) return;
        MemoryBlock list = currentProgram.getMemory().getBlock(".amiga_pointed");
        if (list == null) return;
        byte[] raw = new byte[(int) list.getSize()];
        list.getBytes(list.getStart(), raw);
        java.nio.ByteBuffer pointed = java.nio.ByteBuffer.wrap(raw);       // big endian
        // Places the program points to become functions if they hold valid code and are not already known as something else.
        // A routine that never returns is not a "valid subroutine", but its code is valid (tasks in a game loop forever).
        Listing listing = currentProgram.getListing();
        PseudoDisassembler checker = new PseudoDisassembler(currentProgram);
        while (pointed.remaining() >= 4) {
            Address a = toAddr(Integer.toUnsignedLong(pointed.getInt()));
            if (listing.getFunctionContaining(a) != null || listing.getDefinedDataContaining(a) != null) continue;
            boolean read = listing.getInstructionAt(a) != null;     // Ghidra has read it as code, but nothing calls it directly
            if (!read && listing.getInstructionContaining(a) != null) continue;
            if (read || (checker.isValidSubroutine(a, true) || checker.isValidCode(a)) && disassemble(a)) createFunction(a, null);
        }
        analyzeChanges(currentProgram);
    }

    /** Where each part of the file is loaded, so a file offset can be turned into an address. */
    private List<Object> blocks() {
        List<Object> all = new ArrayList<>();
        for (MemoryBlock b : currentProgram.getMemory().getBlocks())
            for (MemoryBlockSourceInfo i : b.getSourceInfos())
                if (i.getFileBytesOffset() >= 0 && !b.getName().equals(".amiga_pointed"))
                    all.add(List.of(i.getFileBytesOffset(), i.getLength(), key(i.getMinAddress())));
        return all;
    }

    private String stringOf(Data d) {
        if (!d.hasStringValue()) return null;
        String s = StringDataInstance.getStringDataInstance(d).getStringValue();
        return s == null ? null : s.substring(0, Math.min(s.length(), MAX_TEXT));
    }

    private String decompile(JsonArray addresses) throws Exception {
        DecompInterface decompiler = new DecompInterface();
        decompiler.openProgram(currentProgram);
        StringBuilder out = new StringBuilder();
        for (JsonElement e : addresses) {
            Function f = getFunctionContaining(toAddr(Long.parseUnsignedLong(e.getAsString(), 16)));
            if (f == null) {
                out.append("// 0x").append(e.getAsString()).append(": no function here\n");
                continue;
            }
            DecompileResults r = decompiler.decompileFunction(f, 60, monitor);
            out.append("// function 0x").append(key(f.getEntryPoint())).append(' ').append(f.getName()).append('\n');
            out.append(r.decompileCompleted() ? r.getDecompiledFunction().getC() : "// failed: " + r.getErrorMessage()).append('\n');
        }
        decompiler.dispose();
        return out.toString();
    }
}
